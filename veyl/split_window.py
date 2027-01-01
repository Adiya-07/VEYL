"""Windows split workflow with one atomic publication for both PDF parts."""
import os
import shutil
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .merge_window import confirm_replacement, inspect_input, preview_page
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, safe_path
from .pdf_assembly import recheck_selection, selection_state, stage_split
from .session import _selection_identity
from .editing import preserve_original


class OriginalKept(OSError):
    """The split succeeded and the original could not be removed."""


def _check_removal(source, identity):
    policy = AccessPolicy.load()
    policy.check(source.parent, write=True)
    if _selection_identity(policy.check(source, write=True)) != identity:
        raise PathDenied("The selected original changed.")


def split_copy(item, after, destination, confirm, *, replace=False):
    source, identity, count = item
    if os.name != "nt":
        raise PathDenied("Saving split PDFs currently requires Windows.")
    if type(after) is not int or not 1 <= after < count:
        raise PathDenied(f"Choose a page from 1 to {count - 1}.")
    state = selection_state([source], [destination])
    inputs, (target,), _ = state
    if inputs != ((source, identity),):
        raise PathDenied("The selected PDF changed. Choose it again.")
    if replace:
        _check_removal(source, identity)
    if not confirm(target):
        return None
    recheck_selection(state)
    if replace:
        _check_removal(source, identity)
    # Stage both parts on the destination volume and expose them together.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".veyl-split-") as folder:
        staging = Path(folder)
        snapshot = staging / "input.pdf"
        shutil.copyfile(source, snapshot)
        recheck_selection(state)
        parts = staging / "parts"
        parts.mkdir()
        stage_split(snapshot, parts / "Part 1.pdf", parts / "Part 2.pdf", after)
        recheck_selection(state)
        # Windows rename refuses to replace an existing destination.
        if replace:
            _check_removal(source, identity)
        os.rename(safe_path(parts), target)
        if replace:
            try:
                _check_removal(source, identity)
                preserve_original(source, identity)
                _check_removal(source, identity)
                source.unlink()
            except (OSError, ValueError) as exc:
                raise OriginalKept(f"Both parts were saved in {target}. Original removal failed: {exc}") from exc
    return target


class SplitWindow:
    def __init__(self, root):
        self.item = None
        self.page = 1
        self.image = None
        self.cut = tk.StringVar(value="1")
        root.title("VEYL • Split PDF")
        panel = ttk.Frame(root, padding=18)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Split PDF", font=("Segoe UI", 20)).pack(anchor="w")
        ttk.Button(panel, text="Choose PDF", command=self.browse).pack(anchor="w", pady=8)
        self.caption = ttk.Label(panel, text="Choose a PDF with at least two pages.", wraplength=480)
        self.caption.pack()
        self.picture = ttk.Label(panel, anchor="center")
        self.picture.pack(fill="both", expand=True)
        nav = ttk.Frame(panel)
        nav.pack(pady=6)
        ttk.Button(nav, text="Previous page", command=lambda: self.preview(self.page - 1)).pack(side="left")
        ttk.Button(nav, text="Next page", command=lambda: self.preview(self.page + 1)).pack(side="left")
        cut = ttk.Frame(panel)
        cut.pack(pady=8)
        ttk.Label(cut, text="Split after page").pack(side="left")
        self.cut_box = ttk.Spinbox(cut, from_=1, to=1, textvariable=self.cut, width=7)
        self.cut_box.pack(side="left", padx=6)
        self.ranges = ttk.Label(panel)
        self.ranges.pack()
        self.save_button = ttk.Button(panel, text="Save both parts…", command=self.save, state="disabled")
        self.save_button.pack(anchor="e", pady=8)
        self.replace_button = ttk.Button(panel, text="Replace original with both parts…",
                                         command=lambda: self.save(replace=True), state="disabled")
        self.replace_button.pack(anchor="e")
        self.cut.trace_add("write", self.update_ranges)

    def browse(self):
        value = filedialog.askopenfilename(initialdir=DEFAULT_WORKSPACE,
                                           filetypes=[("PDF documents", "*.pdf")])
        if value:
            self.choose(value)

    def choose(self, value):
        try:
            item = inspect_input(Path(value).absolute())
            if item[2] < 2:
                raise PathDenied("Choose a PDF with at least two pages.")
        except Exception as exc:
            messagebox.showerror("Could not open PDF", str(exc))
            return
        self.item = item
        self.cut_box.configure(to=item[2] - 1)
        self.cut.set("1")
        self.preview(1)

    def preview(self, page):
        if self.item is None:
            return
        path, identity, count = self.item
        self.page = min(count, max(1, page))
        title = f"{path.name} • Page {self.page} of {count}"
        self.picture.configure(image="")
        self.image = None
        try:
            self.image = preview_page(path, identity, self.page)
            self.picture.configure(image=self.image)
        except Exception:
            title += " • Preview unavailable"
        self.caption.configure(text=title)

    def update_ranges(self, *_):
        if self.item is None:
            return
        count = self.item[2]
        try:
            after = int(self.cut.get())
        except ValueError:
            after = 0
        if 1 <= after < count:
            self.ranges.configure(text=f"Part 1 · pages 1–{after}     Part 2 · pages {after + 1}–{count}")
            self.save_button.configure(state="normal")
            self.replace_button.configure(state="normal")
        else:
            self.ranges.configure(text=f"Enter a page from 1 to {count - 1}.")
            self.save_button.configure(state="disabled")
            self.replace_button.configure(state="disabled")

    def save(self, *, replace=False):
        item = self.item
        if item is None:
            return
        after = int(self.cut.get())
        ranges = self.ranges.cget("text")
        parent = filedialog.askdirectory(initialdir=item[0].parent, mustexist=True,
                                         title="Choose where to save the new split folder")
        if not parent:
            return
        destination = Path(parent) / f"{item[0].stem} - Split"
        def confirm(target):
            if replace:
                return confirm_replacement("Replace original", f"{ranges}\n\nSave both parts in {target} and remove {item[0]} after saving a verified sibling backup?")
            return os.environ.get("VEYL_CONFIRM_FILES", "0") == "0" or messagebox.askyesno("Confirm split", f"{ranges}\n\nSave both PDFs in a new folder?\n{target}")
        try:
            result = split_copy(item, after, destination, confirm, replace=replace)
        except OriginalKept as exc:
            messagebox.showwarning("Both parts saved", str(exc))
            return
        except Exception as exc:
            messagebox.showerror("Could not save split PDFs", str(exc))
            return
        if result and messagebox.askyesno("Both parts saved", f"Saved in {result}\n\nOpen the folder?"):
            os.startfile(result)


def main():
    root = tk.Tk()
    window = SplitWindow(root)
    if len(sys.argv) > 1:
        window.choose(sys.argv[1])
    root.mainloop()


if __name__ == "__main__":
    main()
