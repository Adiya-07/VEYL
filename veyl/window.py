"""The shared VEYL desktop entry point."""
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .executor import execute_tool_call
from .fast_path import run_fast_command
from .conversion_commands import run_conversion_command
from .image_commands import run_image_command
from .media_commands import run_media_command
from .archive_commands import run_archive_command
from .apps import AppController
from .app_commands import run_app_command
from .window_session import WindowSession
from .language import normalize_read_command, run_file_intent
from .merge_window import MergeWindow
from .page_editor_window import PageEditorWindow
from .path_policy import DEFAULT_WORKSPACE
from .pdf_commands import run_pdf_command
from .pdf_compression import compress_pdf, format_size
from .pdf_merge import inspect_input
from .permissions import RiskTier
from .semantic import run_semantic, run_local_intent
from .nlu import is_negated
from .session import SessionContext, is_context_clear
from .split_window import SplitWindow


class VeylWindow:
    def __init__(self, root):
        self.root = root
        from .ollama_planner import OllamaPlanner
        self.planner = OllamaPlanner()
        self.apps = AppController()
        self.window_session = WindowSession()
        self.context = SessionContext(
            executor=lambda name, args: execute_tool_call(name, args, request_user=self.confirm)
        )
        root.title("VEYL")
        root.minsize(620, 430)
        panel = ttk.Frame(root, padding=22)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="VEYL", font=("Segoe UI", 24)).pack(anchor="w")
        ttk.Label(panel, text=f"Workspace · {DEFAULT_WORKSPACE}", wraplength=570).pack(anchor="w", pady=(2, 16))
        ttk.Label(panel, text="What would you like to do?").pack(anchor="w")
        command_row = ttk.Frame(panel)
        command_row.pack(fill="x", pady=(4, 7))
        self.entry = ttk.Entry(command_row)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _: self.submit())
        self.entry.focus_set()
        ttk.Button(command_row, text="Run", command=self.submit).pack(side="left", padx=(8, 0))
        ttk.Label(panel, text="Try find all .pdf files, then merge those PDFs.").pack(anchor="w")
        results = ttk.Frame(panel)
        results.pack(fill="both", expand=True, pady=(12, 14))
        self.results = tk.Text(results, height=9, wrap="word", state="disabled", font=("Segoe UI", 10))
        scroll = ttk.Scrollbar(results, command=self.results.yview)
        self.results.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.results.pack(side="left", fill="both", expand=True)
        tools = ttk.Frame(panel)
        tools.pack(fill="x")
        for label, window, options in [
            ("Merge PDFs", MergeWindow, {}),
            ("Split PDF", SplitWindow, {}),
            ("Rearrange Pages", PageEditorWindow, {}),
            ("Add Text", PageEditorWindow, {"add_text": True}),
            ("Correct Text", PageEditorWindow, {"correct_text": True}),
        ]:
            ttk.Button(tools, text=label,
                       command=lambda factory=window, kwargs=options: factory(tk.Toplevel(root), **kwargs)
                       ).pack(side="left", padx=(0, 6))
        image_tools = ttk.Frame(panel)
        image_tools.pack(fill="x", pady=(8, 0))
        ttk.Button(image_tools, text="Photos to PDF", command=lambda: self.open_image_tool(False)).pack(side="left")
        ttk.Button(image_tools, text="Resize Image", command=lambda: self.open_image_tool(True)).pack(side="left", padx=6)
        ttk.Button(image_tools, text="Compress PDF", command=self.compress).pack(side="left")
        ttk.Button(image_tools, text="Convert File", command=self.convert).pack(side="left", padx=6)

    def convert(self):
        from .conversion import convert_file, supported_targets
        options = {"parent": self.root}
        source = filedialog.askopenfilename(initialdir=DEFAULT_WORKSPACE, **options)
        if not source:
            return
        targets = supported_targets(source)
        if not targets:
            messagebox.showerror("Unsupported format", "No conversion adapter for this file.", **options)
            return
        target = filedialog.asksaveasfilename(initialdir=Path(source).parent,
                    initialfile=Path(source).stem + "." + targets[0],
                    filetypes=[(fmt.upper(), "*." + fmt) for fmt in targets], **options)
        if not target:
            return
        try:
            result = convert_file(source, target, request_user=self.confirm)
            if result:
                self.context.remember(result)
                messagebox.showinfo("Converted copy saved", str(result), **options)
        except Exception as exc:
            messagebox.showerror("Conversion refused", str(exc), **options)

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
        if request.tier == RiskTier.DESTRUCTIVE:
            return simpledialog.askstring("Confirm action", f"{request.plan}\n\n{request.warning}\n\n{request.prompt}",
                                          parent=self.root)
        confirmed = messagebox.askyesno("Confirm action", request.plan, parent=self.root)
        return "y" if confirmed else None

    def classify_conversion(self, text):
        return self.planner.classify_conversion(text)

    def run(self, text):
        text = normalize_read_command(text.strip())
        if is_context_clear(text):
            self.window_session.clear()
            self.apps.forget()
        contextual = self.context.handle(text)
        if contextual is not None:
            return str(contextual)
        if is_negated(text):
            self.context.clear()
            self.window_session.clear()
            self.apps.forget()
            return "No action taken. Please clarify your request."
        def terminal_only(command):
            raise ValueError(f"Use the VEYL terminal for {command!r}.")
        return self.route(text, terminal_only)

    def route(self, text, terminal_only):
        previous = getattr(self.context, "resume_route", None)
        self.context.resume_route = lambda: self.route(text, terminal_only)
        try:
            return self._route(text, terminal_only)
        finally:
            self.context.resume_route = previous

    def _route(self, text, terminal_only):
        for action in (
            lambda: run_app_command(text, self.apps, request_user=self.confirm, classify=self.planner.classify_app, window_session=self.window_session),
            lambda: run_archive_command(text, context=self.context, request_user=self.confirm),
            lambda: run_image_command(text, context=self.context, request_user=self.confirm),
            lambda: run_media_command(text, context=self.context, request_user=self.confirm),
            lambda: run_conversion_command(text, context=self.context, request_user=self.confirm,
                                           classify=self.classify_conversion),
            lambda: run_pdf_command(text, self.context.execute, context=self.context, request_user=self.confirm, classify=self.planner.classify_pdf),
            lambda: run_file_intent(text, execute=self.context.execute, context=self.context),
            lambda: run_fast_command(text, execute=self.context.execute),
            lambda: run_local_intent(text, terminal_only, execute=self.context.execute, context=self.context),
        ):
            result = action()
            if result is not None:
                return str(result)
        return run_semantic(text, self.planner.classify, terminal_only,
                            execute=self.context.execute, context=self.context)

    def submit(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        try:
            result = self.run(text)
        except Exception as exc:
            self.window_session.clear()
            result = f"Request failed: {exc}"
        self.results.configure(state="normal")
        self.results.insert("end", f"You: {text}\n{result}\n\n")
        self.results.configure(state="disabled")
        self.results.see("end")


def main():
    root = tk.Tk()
    VeylWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
