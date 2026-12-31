"""The shared VEYL desktop entry point."""
import tkinter as tk
import re
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .executor import execute_tool_call, history_text
from .desktop_job import DesktopJob
from .apps import AppController
from .window_session import WindowSession
from .language import normalize_read_command
from .merge_window import MergeWindow
from .page_editor_window import PageEditorWindow
from .path_policy import DEFAULT_WORKSPACE
from .pdf_compression import compress_pdf, format_size
from .pdf_merge import inspect_input
from .permissions import ConfirmationRequest, RiskTier, interactive_files, routine_files_enabled
from .permission_commands import handle_permission, parse_permission
from .recovery import handle_recovery
from .undo import handle_undo
from .nlu import is_negated
from .session import SessionContext, is_context_clear
from .memory import clears_inference_cache
from .split_window import SplitWindow


READ_VIEWS = {
    "history": "history", "permissions": "permissions", "list permissions": "permissions",
    "recovery": "recycle bin", "list recovery": "recycle bin", "recycle bin": "recycle bin",
    "undo list": "undo list", "retention": "retention",
}
EXPLICIT_RECOVERY = re.compile(r"(restore|undo) ([0-9a-f]{32})", re.I)
TERMINAL_RECOVERY = re.compile(r"(?:keep|unkeep) [0-9a-f]{32}|retention \d{1,3}|empty bin", re.I)


def chat_actions(context):
    if context.paused:
        return [("Resume", "resume"), ("Cancel", "cancel")]
    pending = [("Pause", "pause"), ("Cancel", "cancel")]
    if context.workflow:
        return [("Review steps", "review workflow"), ("Accept workflow", "accept workflow")] + pending
    if context.creation_type:
        return [(name, name) for name in ("PDF", "Word", "Excel", "TXT")] + pending
    if context.language_dialogue:
        choices = getattr(context.language_dialogue, "choices", ())
        if choices:
            return [(choice.title(), choice) for choice in choices] + pending
        plan = getattr(context.language_dialogue, "plan", None)
        return ([("Accept plan", "accept plan")] if plan and not plan.missing else []) + pending
    if context.file_choice:
        return [("Cancel", "cancel")]
    actions = [("Recent files", "recent files"), ("What next?", "what next")]
    if context.goal_report:
        actions.append(("Goal status", "goal status"))
        if context.goal_report.finished and context.goal_report.layout:
            actions[1] = ("Replan goal", "replan goal")
    if context.copy_origin:
        actions.append(("Use original", "use the original"))
    return actions + [("Help", "help")]


class VeylWindow:
    def __init__(self, root):
        self.root = root
        self.job = DesktopJob()
        self.buttons = []
        root.protocol("WM_DELETE_WINDOW", self.close)
        from .ollama_planner import OllamaPlanner
        self.planner = OllamaPlanner()
        self.apps = AppController()
        self.window_session = WindowSession()
        self.context = SessionContext(
            executor=lambda name, args: execute_tool_call(name, args, request_user=self.confirm)
        )
        root.title("VEYL")
        root.minsize(820, 580)
        root.geometry("1040x720")
        ink, accent, paper = "#18293d", "#126451", "#f3f6f8"
        root.configure(bg=paper)
        self.rail = rail = tk.Frame(root, bg=ink, width=206)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)
        tk.Label(rail, text="V E Y L", fg="#9ce5ce", bg=ink,
                 font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=20, pady=(20, 18))
        def section(title):
            tk.Label(rail, text=title, fg="#99b1c9", bg=ink,
                     font=("Segoe UI", 9, "bold")).pack(anchor="w", padx=20, pady=(14, 6))
        def link(label, action):
            button = tk.Button(rail, text=label, command=action, anchor="w", bg=ink, fg="#f0f5fa",
                               activebackground="#2e4560", activeforeground="white", relief="flat",
                               bd=0, padx=20, pady=4, font=("Segoe UI", 10), cursor="hand2")
            button.pack(fill="x")
            self.buttons.append(button)
        section("WORKSPACE")
        for title, command in [("Recent files", "recent files"), ("Workflow history", "workflow history"),
                               ("Recycle bin", "recycle bin")]:
            link(title, lambda value=command: self.quick_reply(value))
        section("DOCUMENT TOOLS")
        for label, window, options in [
            ("Merge PDFs", MergeWindow, {}),
            ("Split PDF", SplitWindow, {}),
            ("Rearrange pages", PageEditorWindow, {}),
            ("Add text", PageEditorWindow, {"add_text": True}),
            ("Correct text", PageEditorWindow, {"correct_text": True}),
        ]:
            link(label, lambda factory=window, kwargs=options: factory(tk.Toplevel(root), **kwargs))
        link("Photos to PDF", lambda: self.open_image_tool(False))
        link("Resize image", lambda: self.open_image_tool(True))
        link("Compress PDF", self.compress)
        link("Convert file", self.convert)
        panel = tk.Frame(root, bg=paper, padx=22, pady=18)
        panel.pack(fill="both", expand=True)
        header = tk.Frame(panel, bg=paper)
        header.pack(fill="x")
        tk.Label(header, text="Conversation", bg=paper, fg=ink,
                 font=("Segoe UI", 17, "bold")).pack(side="left")
        self.status = tk.Label(header, text="Ready", bg=paper, fg=accent, font=("Segoe UI", 10, "bold"))
        self.status.pack(side="right")
        self.focus_label = tk.Label(panel, text=str(DEFAULT_WORKSPACE), bg=paper, fg="#50657a",
                                    anchor="w", justify="left", font=("Segoe UI", 10))
        self.focus_label.pack(fill="x", pady=(3, 14))
        panel.bind("<Configure>", lambda e: self.focus_label.configure(wraplength=max(250, e.width - 48)))
        results = tk.Frame(panel, bg="white", highlightthickness=1, highlightbackground="#d9e2ea")
        results.pack(fill="both", expand=True)
        self.results = tk.Text(results, height=8, width=30, wrap="word", state="disabled",
                               font=("Segoe UI", 11), bg="white", fg=ink, padx=20, pady=16,
                               relief="flat", spacing2=4, selectbackground="#b3d7ef", selectforeground=ink)
        self.results.tag_configure("you", foreground=accent, justify="right", lmargin1=65,
                                   lmargin2=65, spacing1=12, spacing3=10, font=("Segoe UI", 11, "bold"))
        self.results.tag_configure("assistant", rmargin=30, spacing1=3)
        self.results.tag_configure("step", background="#eaf6f1", foreground="#134d42",
                                   lmargin1=8, lmargin2=28, spacing1=6, spacing3=6)
        scroll = ttk.Scrollbar(results, command=self.results.yview)
        self.results.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.results.pack(side="left", fill="both", expand=True)
        self.actions = tk.Frame(panel, bg=paper)
        self.actions.pack(fill="x", pady=(10, 8))
        command_row = tk.Frame(panel, bg="white", highlightthickness=1, highlightbackground="#becdd9")
        command_row.pack(fill="x")
        self.entry = tk.Entry(command_row, font=("Segoe UI", 12), relief="flat", width=18,
                              bg="white", fg=ink, insertbackground=accent)
        self.entry.pack(side="left", fill="x", expand=True, padx=14, ipady=8)
        self.entry.bind("<Return>", lambda _: self.submit())
        self.entry.focus_set()
        send = tk.Button(command_row, text="Send", bg=accent, fg="white", relief="flat",
                         font=("Segoe UI", 10, "bold"), activebackground="#084638",
                         activeforeground="white", command=self.submit, padx=18, pady=6, cursor="hand2")
        send.pack(side="right", padx=6, pady=6)
        self.buttons.append(send)
        self.append_result("What would you like to work on?\n\n"
                           "Try “Set up a folder called Semester with blank notes.txt and blank marks.xlsx”.\n\n")
        self.refresh_actions()

    def revise_step(self):
        plan = self.context.workflow
        if self.job.busy or not plan or not plan.clauses:
            return
        if self.entry.get().strip():
            self.status.configure(text="Send or clear your draft first.")
            return
        number = simpledialog.askinteger("Edit plan", "Which step?", parent=self.root,
                                         minvalue=1, maxvalue=len(plan.clauses))
        if number:
            prefix = f"change step {number} to "
            self.entry.insert(0, prefix + plan.clauses[number - 1])
            self.entry.selection_range(len(prefix), "end")
            self.entry.focus_set()

    def refresh_actions(self):
        for button in self.actions.winfo_children():
            self.buttons.remove(button)
            button.destroy()
        plan = self.context.workflow
        label = f"Review  ·  {len(plan.steps)} step(s)" if plan else str(self.context.path or DEFAULT_WORKSPACE)
        self.focus_label.configure(text=label)
        if plan and plan.clauses:
            self.add_button(self.actions, "Edit step", self.revise_step, padx=(0, 5))
        for label, command in chat_actions(self.context):
            self.add_button(self.actions, label, lambda value=command: self.quick_reply(value), padx=(0, 5))

    def quick_reply(self, command):
        if self.job.busy:
            return
        if self.entry.get().strip():
            self.status.configure(text="Send or clear your draft first.")
            return
        self.entry.insert(0, command)
        self.submit()

    def add_button(self, parent, label, action, **pack):
        button = ttk.Button(parent, text=label, width=len(label) + 2, command=action)
        button.pack(side="left", **pack)
        self.buttons.append(button)

    def close(self):
        if self.job.busy:
            messagebox.showinfo("Command in progress",
                                "Wait for the current command to finish before closing VEYL.",
                                parent=self.root)
            return
        self.root.destroy()

    @interactive_files
    def convert(self):
        from .conversion import convert_file, supported_targets, conversion_help
        options = {"parent": self.root}
        source = filedialog.askopenfilename(initialdir=DEFAULT_WORKSPACE, **options)
        if not source:
            return
        targets = supported_targets(source)
        if not targets:
            messagebox.showerror("Unsupported format", conversion_help(source), **options)
            return
        target = filedialog.asksaveasfilename(initialdir=Path(source).parent,
                    initialfile=Path(source).stem + "." + targets[0],
                    filetypes=[(fmt.upper(), "*." + fmt) for fmt in targets], **options)
        if not target:
            return
        try:
            result = convert_file(source, target, request_user=self.confirm)
            if result:
                self.context.remember(result, output=True)
                messagebox.showinfo("Converted copy saved", str(result), **options)
        except Exception as exc:
            messagebox.showerror("Conversion refused", str(exc), **options)

    @interactive_files
    def compress(self):
        options = {"parent": self.root, "filetypes": [("PDF documents", "*.pdf")]}
        source = filedialog.askopenfilename(initialdir=DEFAULT_WORKSPACE, **options)
        if not source:
            return
        path = Path(source)
        try:
            item = inspect_input(path)
            target = filedialog.asksaveasfilename(initialdir=path.parent, defaultextension=".pdf",
                                                 initialfile=f"{path.stem} - compressed.pdf", **options)
            if not target:
                return

            def confirm_sizes(before, after):
                if routine_files_enabled():
                    return True
                saving = 100 * (before - after) / before
                return messagebox.askyesno("Save compressed copy?",
                                           f"Original  {format_size(before)}\n"
                                           f"Compressed  {format_size(after)} ({saving:.1f}% smaller)\n\n"
                                           f"Save to {target}?", parent=self.root)

            result = compress_pdf(item, target, confirm_sizes)
        except Exception as exc:
            messagebox.showerror("Could not compress PDF", str(exc), parent=self.root)
            return
        if result.path:
            messagebox.showinfo("Compressed copy saved", result.path, parent=self.root)
        elif result.status == "already optimized":
            messagebox.showinfo("No smaller copy", "Lossless compression did not make this PDF smaller.",
                                parent=self.root)

    def open_image_tool(self, resize):
        try:
            from .image_window import ImageWindow
        except ImportError as exc:
            messagebox.showerror("Image tools unavailable", str(exc), parent=self.root)
            return
        ImageWindow(tk.Toplevel(self.root), resize=resize)


    def confirm(self, request):
        job = getattr(self, "job", None)
        if isinstance(job, DesktopJob):
            return job.confirm(request, self.show_confirmation)
        return VeylWindow.show_confirmation(self, request)

    def show_confirmation(self, request):
        if request.tier == RiskTier.DESTRUCTIVE:
            return simpledialog.askstring("Confirm action", f"{request.plan}\n\n{request.warning}\n\n{request.prompt}",
                                          parent=self.root)
        detail = request.plan + (f"\n\n{request.warning}" if request.warning else "")
        confirmed = messagebox.askyesno("Confirm action", detail, parent=self.root)
        return "y" if confirmed else None

    def classify_conversion(self, text):
        return self.planner.classify_conversion(text)

    def run(self, text):
        text = normalize_read_command(text.strip())
        if is_context_clear(text) or clears_inference_cache(text):
            self.planner.clear_understanding_cache()
        if is_context_clear(text):
            self.window_session.clear()
            self.apps.forget()
        command = text.casefold()
        if command in READ_VIEWS:
            return self.read_view(READ_VIEWS[command])
        if EXPLICIT_RECOVERY.fullmatch(text):
            return self.recover(text)
        if parse_permission(text) is not None or TERMINAL_RECOVERY.fullmatch(text):
            self.context.clear()
            self.window_session.clear()
            return "Use the VEYL terminal for permission, retention, pinning or permanent bin changes. No action taken."
        contextual = self.context.handle(text)
        if contextual is not None:
            return str(contextual)
        if is_negated(text):
            self.context.clear()
            self.window_session.clear()
            self.apps.forget()
            return "No action taken. Please clarify your request."
        return self.route(text, self.read_view)

    def read_view(self, command):
        # This callback is also available to grounded read-only intents.
        # Never dispatch mutable terminal commands from the router.
        if command not in {"history", "permissions", "recycle bin", "undo list", "retention"}:
            raise ValueError("Unsupported read-only view.")
        self.context.workflow = None
        self.context.workflow_rollback = None
        self.context.file_choice = None
        self.context.creation_type = None
        self.context.language_dialogue = None
        if command == "history":
            return history_text()
        lines = []
        def deny(_):
            raise ValueError("Read-only views cannot request write approval.")
        handler = (handle_permission if command == "permissions" else
                   handle_undo if command == "undo list" else handle_recovery)
        if not handler(command, ask=deny, show=lines.append):
            raise ValueError("Unsupported read-only view.")
        return "\n".join(lines) or "No records."

    def recover(self, text):
        # This method is entered only by the direct GUI command box. It is
        # not supplied to the router or model as a callable capability.
        match = EXPLICIT_RECOVERY.fullmatch(text)
        if match is None:
            raise ValueError("Specify an explicit recovery or undo ID.")
        action, record_id = (part.casefold() for part in match.groups())
        self.context.clear()
        self.window_session.clear()
        lines = []
        def ask(prompt):
            request = ConfirmationRequest(action, RiskTier.DESTRUCTIVE, "\n".join(lines),
                                          "Review the exact file and operation. Closing the dialog cancels.", prompt)
            response = self.confirm(request)
            return response if isinstance(response, str) else ""
        handler = handle_recovery if action == "restore" else handle_undo
        handler(f"{action} {record_id}", show=lines.append, ask=ask)
        return "\n".join(lines) or "No action taken."

    def route(self, text, read_command):
        from .router import route_request
        return route_request(text, planner=self.planner, context=self.context, apps=self.apps,
                             window_session=self.window_session, read_command=read_command,
                             request_user=self.confirm)

    def append_result(self, text):
        self.results.configure(state="normal")
        start = self.results.index("end-1c")
        self.results.insert("end", text)
        self.results.tag_add("you" if text.startswith("You: ") else "assistant", start, "end-1c")
        if text.startswith("Review this workflow"):
            for offset, line in enumerate(text.splitlines()):
                if re.match(r"^\d+\. ", line):
                    pos = f"{start} + {offset} lines"
                    self.results.tag_add("step", pos, pos + " lineend")
        self.results.configure(state="disabled")
        self.results.see("end")

    def set_busy(self, busy):
        state = "disabled" if busy else "normal"
        self.entry.configure(state=state)
        for button in self.buttons:
            button.configure(state=state)
        self.status.configure(text="Working…" if busy else "Ready")
        if not busy:
            if hasattr(self, "actions"):
                self.refresh_actions()
            self.entry.focus_set()

    def submit(self):
        if self.job.busy:
            return
        text = self.entry.get().strip()
        if not text:
            return
        if any(isinstance(child, tk.Toplevel) for child in self.root.winfo_children()):
            messagebox.showinfo("Tool window open", "Close the open tool windows before running a command.",
                                parent=self.root)
            return
        self.entry.delete(0, "end")
        self.append_result(f"You: {text}\n")
        self.set_busy(True)
        try:
            self.job.start(interactive_files(lambda: self.run(text)))
        except Exception as exc:
            self.append_result(f"Could not start command: {exc}\n\n")
            self.set_busy(False)
            return
        self.root.after(50, self.poll_job)

    def poll_job(self):
        completion = self.job.poll(self.show_confirmation)
        if completion is None:
            self.root.after(50, self.poll_job)
            return
        kind, result = completion
        if kind == "error":
            self.window_session.clear()
            self.context.clear()
            result = f"Request failed: {result}"
        elif isinstance(getattr(self, "context", None), SessionContext):
            result = self.context.with_suggestions(result)
        self.append_result(f"{result}\n\n")
        self.set_busy(False)


def main():
    root = tk.Tk()
    VeylWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
