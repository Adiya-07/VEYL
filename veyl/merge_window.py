"""Local PDF merge window. Run with python -m veyl.merge_window."""
import os
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, safe_path
from .pdf_assembly import recheck_selection, selection_state, stage_merge
from .pdf_tools import _check_size, _reader
from .publication import _publish_new
from .session import _selection_identity


def inspect_input(value):
    path = AccessPolicy.load().check(value)
    if path.suffix.lower() != ".pdf":
        raise PathDenied("Choose a PDF file.")
    identity = _selection_identity(path)
    _check_size(path)
    with path.open("rb") as stream:
        reader = _reader(stream)
        if any(key in reader.trailer["/Root"] for key in ("/AcroForm", "/Perms")):
            raise PathDenied("Forms and certified PDFs cannot be merged yet.")
        count = len(reader.pages)
    if _selection_identity(path) != identity:
        raise PathDenied("File changed. Add it again.")
    return path, identity, count


def merge_copy(items, output, confirm, *, replace=False):
    if len(items) < 2 or Path(output).suffix.lower() != ".pdf":
        raise PathDenied("Choose at least two PDFs and a new PDF filename.")
    state = selection_state([item[0] for item in items], [output], replace=replace)
    inputs, (target,) = state
    if inputs != tuple((path, identity) for path, identity, _ in items):
        raise PathDenied("A selected file changed. Remove it and add it again.")
    if not confirm(inputs, target):
        return None
    recheck_selection(state, replace=replace)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".veyl-merge-") as folder:
        snapshots = []
        for i, (path, identity) in enumerate(inputs):
            if _selection_identity(AccessPolicy.load().check(path)) != identity:
                raise PathDenied("An input changed before copying.")
            snapshot = Path(folder) / f"{i}.pdf"
            shutil.copyfile(path, snapshot)
            snapshots.append(snapshot)
        recheck_selection(state, replace=replace)
        staged = Path(folder) / "merged.pdf"
        stage_merge(snapshots, staged)
        recheck_selection(state, replace=replace)
        if replace:
            os.replace(safe_path(staged), target)
        else:
            _publish_new(safe_path(staged), target)
    return target


def preview_page(path, identity, page, *, crop=False):
    if _selection_identity(AccessPolicy.load().check(path)) != identity:
        raise PathDenied("File changed. Add it again.")
    command = ["pdftoppm", "-f", str(page), "-l", str(page), "-scale-to", "320",
               "-singlefile", str(path)]
    if crop:
        command.insert(1, "-cropbox")
    data = subprocess.run(command, capture_output=True, check=True, timeout=12,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return tk.PhotoImage(data=data, format="PPM")


def confirm_replacement(title, details):
    return simpledialog.askstring(title, f"{details}\n\nType REPLACE to confirm.") == "REPLACE"


class MergeWindow:
    def __init__(self, root):
        self.root = root
        self.items = []
        self.page = 1
        self.image = None
        root.title("VEYL • Merge PDFs")
        panel = ttk.Frame(root, padding=18)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Merge PDFs", font=("Segoe UI", 20)).pack(anchor="w")
        ttk.Label(panel, text="Add PDFs in reading order. Select a file to preview its pages.").pack(anchor="w", pady=6)
        self.files = tk.Listbox(panel, width=68, height=5, exportselection=False)
        self.files.pack(fill="x")
        self.files.bind("<<ListboxSelect>>", lambda _: self.preview(1))
        bar = ttk.Frame(panel)
        bar.pack(fill="x", pady=8)
        for label, fn in [("Add PDFs", self.browse), ("Move up", lambda: self.move(-1)),
                          ("Move down", lambda: self.move(1)), ("Remove", self.remove)]:
            ttk.Button(bar, text=label, command=fn).pack(side="left", padx=2)
        self.picture = ttk.Label(panel, anchor="center")
        self.picture.pack(fill="both", expand=True)
        self.caption = ttk.Label(panel, wraplength=520)
        self.caption.pack(pady=5)
        nav = ttk.Frame(panel)
        nav.pack()
        for label, step in [("Previous page", -1), ("Next page", 1)]:
            ttk.Button(nav, text=label, command=lambda d=step: self.preview(self.page+d)).pack(side="left")
        self.save_button = ttk.Button(panel, text="Save merged copy…", command=self.save)
        self.save_button.pack(anchor="e", pady=8)
        self.replace_button = ttk.Button(panel, text="Replace selected original…",
                                         command=lambda: self.save(replace=True))
        self.replace_button.pack(anchor="e")
        self.refresh(0)

    def index(self):
        selected = self.files.curselection()
        return selected[0] if selected else None

    def browse(self):
        self.add(filedialog.askopenfilenames(initialdir=DEFAULT_WORKSPACE, filetypes=[("PDF documents", "*.pdf")]))

    def add(self, paths):
        try:
            new = [inspect_input(Path(p)) for p in paths]
            if new:
                i = len(self.items)
                self.items.extend(new)
                self.refresh(i)
        except Exception as exc:
            messagebox.showerror("Could not add PDFs", str(exc))

    def refresh(self, i):
        self.files.delete(0, "end")
        for n, (path, _, count) in enumerate(self.items, 1):
            self.files.insert("end", f"{n}.  {path.name}   ({count} pages)   —   {path.parent}")
        if self.items:
            self.files.selection_set(i)
            self.files.see(i)
        self.save_button.configure(state="normal" if len(self.items) >= 2 else "disabled")
        self.replace_button.configure(state="normal" if len(self.items) >= 2 else "disabled")
        self.preview(1)

    def move(self, delta):
        i = self.index()
        if i is not None and 0 <= i + delta < len(self.items):
            self.items.insert(i + delta, self.items.pop(i))
            self.refresh(i + delta)

    def remove(self):
        i = self.index()
        if i is not None:
            self.items.pop(i)
            self.refresh(max(0, min(i, len(self.items)-1)))

    def preview(self, page):
        self.picture.configure(image="")
        self.image = None
        i = self.index()
        if i is None:
            self.caption.configure(text="")
            return
        path, identity, count = self.items[i]
        self.page = min(count, max(1, page))
        label = f"{path.name} • Page {self.page} of {count}"
        try:
            self.image = preview_page(path, identity, self.page)
            self.picture.configure(image=self.image)
        except FileNotFoundError:
            label += " • Install Poppler for page previews."
        except Exception as exc:
            label += f" • Preview unavailable ({exc})"
        self.caption.configure(text=label)

    def save(self, *, replace=False):
        if replace:
            index = self.index()
            if index is None:
                messagebox.showerror("Select an original", "Select the PDF you want the merged file to replace.")
                return
            dest = self.items[index][0]
        else:
            dest = filedialog.asksaveasfilename(initialdir=self.items[0][0].parent, initialfile="Merged.pdf",
                                            defaultextension=".pdf", filetypes=[("PDF documents", "*.pdf")])
        if not dest:
            return
        def confirm(inputs, target):
            order = "\n".join(f"{i}. {p}" for i, (p, _) in enumerate(inputs, 1))
            if replace:
                return confirm_replacement("Replace original", f"{order}\n\nReplace {target} with the merged PDF? The other inputs stay in place.")
            return messagebox.askyesno("Confirm merge order", f"{order}\n\nSave a new copy at {target}?")
        try:
            result = merge_copy(self.items, dest, confirm, replace=replace)
        except Exception as exc:
            messagebox.showerror("Could not merge PDFs", str(exc))
            return
        if result and messagebox.askyesno("Copy saved", f"Saved to {result}\n\nOpen the merged PDF?"):
            if os.name == "nt":
                os.startfile(result)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(result)])


def main():
    root = tk.Tk()
    window = MergeWindow(root)
    if sys.argv[1:]:
        window.add(sys.argv[1:])
    root.mainloop()


if __name__ == "__main__":
    main()
