"""Local page preview for Rearrange Pages and Add Text."""
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .merge_window import confirm_replacement, inspect_input, preview_page
from .page_editor import save_added_text, save_page_order, text_bytes
from .pdf_correction import save_text_correction
from .path_policy import DEFAULT_WORKSPACE, PathDenied, DirectoryGuard


class PageEditorWindow:
    def __init__(self, root, *, add_text=False, correct_text=False):
        self.add_text = add_text
        self.correct_text = correct_text
        self.item = None
        self.image = None
        self.order = []
        self.labels = {}
        self.unsaved_text = False
        self.selected_text = None
        self.moving = False
        self.drawn = {}
        title = "Correct Text" if correct_text else "Add Text" if add_text else "Rearrange Pages"
        root.title(f"VEYL • {title}")
        panel = ttk.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=title, font=("Segoe UI", 20)).pack(anchor="w")
        ttk.Button(panel, text="Open PDF…", command=self.browse).pack(anchor="w", pady=8)
        body = ttk.Frame(panel)
        body.pack(fill="both", expand=True)
        pages = ttk.Frame(body)
        pages.pack(side="left", fill="y", padx=(0, 12))
        self.listbox = tk.Listbox(pages, width=19, height=16, exportselection=False)
        scrollbar = ttk.Scrollbar(pages, command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", lambda _: self.preview())

        preview = ttk.Frame(body)
        preview.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(preview, width=320, height=320, background="#e9edf2", highlightthickness=0)
        self.canvas.pack()
        if add_text:
            self.canvas.bind("<Button-1>", self.click)
        self.status = ttk.Label(preview, wraplength=320)
        self.status.pack(anchor="w", pady=6)
        controls = ttk.Frame(panel)
        controls.pack(fill="x", pady=6)
        if correct_text:
            actions = []
        elif add_text:
            actions = [("Edit text…", self.edit_label), ("Move text", self.start_move), ("Delete text", self.delete_label)]
        else:
            actions = [("Move up", lambda: self.move_page(-1)), ("Move down", lambda: self.move_page(1))]
        for title, command in actions:
            ttk.Button(controls, text=title, command=command).pack(side="left", padx=3)
        self.save_button = ttk.Button(controls, text="Correct word and save a copy…" if correct_text else "Save a copy…",
                                      command=self.correct_word if correct_text else self.save, state="disabled")
        self.save_button.pack(side="right", padx=3)
        if not (add_text or correct_text):
            self.replace_button = ttk.Button(controls, text="Replace original…",
                                             command=lambda: self.save(replace=True), state="disabled")
            self.replace_button.pack(side="right", padx=3)

    def browse(self):
        path = filedialog.askopenfilename(initialdir=DEFAULT_WORKSPACE, filetypes=[("PDF documents", "*.pdf")])
        if path:
            self.open(path)

    def open(self, path):
        try:
            item = inspect_input(Path(path).absolute())
        except Exception as exc:
            messagebox.showerror("Could not open PDF", str(exc))
            return
        if self.unsaved_text and not messagebox.askyesno("Discard unsaved text?", "Open another PDF and discard these text changes?"):
            return
        self.item = item
        self.labels = {}
        self.unsaved_text = False
        self.order = list(range(1, item[2] + 1))
        self.refresh_list(0)
        self.update_buttons()

    def index(self):
        selected = self.listbox.curselection()
        return selected[0] if selected else None

    def refresh_list(self, index):
        self.listbox.delete(0, "end")
        for page in self.order:
            self.listbox.insert("end", f"Original page {page}")
        self.listbox.selection_set(index)
        self.listbox.see(index)
        self.preview()

    def move_page(self, delta):
        index = self.index()
        if index is None or not 0 <= index + delta < len(self.order):
            return
        self.order.insert(index + delta, self.order.pop(index))
        self.refresh_list(index + delta)
        self.update_buttons()

    def update_buttons(self):
        if self.correct_text:
            self.save_button.configure(state="normal" if self.item else "disabled")
            return
        changed = bool(self.labels) if self.add_text else self.order != list(range(1, len(self.order) + 1))
        self.save_button.configure(state="normal" if changed else "disabled")
        if not self.add_text:
            self.replace_button.configure(state="normal" if changed else "disabled")

    def preview(self):
        index = self.index()
        if index is None:
            return
        self.image = None
        self.selected_text = None
        self.moving = False
        self.canvas.delete("all")
        page = self.order[index]
        path, identity, count = self.item
        try:
            self.image = preview_page(path, identity, page, crop=self.add_text)
            self.canvas.create_image(0, 0, anchor="nw", image=self.image)
        except Exception as exc:
            self.status.configure(text=f"Preview unavailable · {exc}")
            return
        hint = " · Click the page to type." if self.add_text else ""
        self.status.configure(text=f"{path.name} · Page {index + 1} of {count}{hint}")
        self.draw_labels()

    def draw_labels(self):
        self.canvas.delete("label")
        self.drawn = {}
        if self.image is None:
            return
        page = self.order[self.index()]
        for index, (x, y, text) in enumerate(self.labels.get(page, ())):
            color = "#2457b5" if index == self.selected_text else "#15191f"
            label = self.canvas.create_text(x * self.image.width(), y * self.image.height(),
                                            anchor="nw", text=text, fill=color, tags=("label",))
            self.drawn[label] = index

    def prompt_text(self, initial=""):
        text = simpledialog.askstring("Add or edit text", "Enter one line of text.", initialvalue=initial)
        if text is not None:
            try:
                text_bytes(text)
                return text
            except PathDenied as exc:
                messagebox.showerror("Check the text", str(exc))
        return None

    def click(self, event):
        if self.image is None or not (0 <= event.x < self.image.width() and 0 <= event.y < self.image.height()):
            return
        page = self.order[self.index()]
        x, y = event.x / self.image.width(), event.y / self.image.height()
        hits = self.canvas.find_withtag("current")
        hit = self.drawn.get(hits[0]) if hits else None
        if self.moving:
            _, _, text = self.labels[page][self.selected_text]
            self.labels[page][self.selected_text] = (x, y, text)
            self.moving = False
            self.unsaved_text = True
            self.status.configure(text=f"Text moved on page {page}.")
        elif hit is not None:
            self.selected_text = hit
        else:
            text = self.prompt_text()
            if text is None:
                return
            entries = self.labels.setdefault(page, [])
            entries.append((x, y, text))
            self.unsaved_text = True
            self.selected_text = len(entries) - 1
        self.draw_labels()
        self.update_buttons()

    def edit_label(self):
        if self.selected_text is None:
            return
        page = self.order[self.index()]
        x, y, old = self.labels[page][self.selected_text]
        text = self.prompt_text(old)
        if text is not None:
            self.labels[page][self.selected_text] = (x, y, text)
            self.unsaved_text = True
            self.draw_labels()

    def start_move(self):
        if self.selected_text is not None:
            self.moving = True
            self.status.configure(text="Click the new position for the selected text.")

    def delete_label(self):
        if self.selected_text is None:
            return
        page = self.order[self.index()]
        self.labels[page].pop(self.selected_text)
        self.unsaved_text = True
        if not self.labels[page]:
            del self.labels[page]
        self.selected_text = None
        self.moving = False
        self.draw_labels()
        self.update_buttons()

    def correct_word(self):
        index = self.index()
        if index is None:
            return
        page = self.order[index]
        original = simpledialog.askstring("Correct PDF text", f"Enter the word or number as it appears on page {page}.")
        if not original:
            return
        replacement = simpledialog.askstring("Correct PDF text", f"Replace {original!r} with:")
        if not replacement:
            return
        source = self.item[0]
        target = filedialog.asksaveasfilename(initialdir=source.parent, defaultextension=".pdf",
                                             initialfile=f"{source.stem} - corrected.pdf",
                                             filetypes=[("PDF documents", "*.pdf")])
        if not target:
            return
        try:
            result = save_text_correction(self.item, target, page, original, replacement)
        except Exception as exc:
            messagebox.showerror("Could not correct PDF text", str(exc))
            return
        messagebox.showinfo("PDF saved", f"Saved to {result}")

    def save(self, *, replace=False):
        if self.item is None:
            return
        source = self.item[0]
        if replace:
            try:
                folders = DirectoryGuard.for_files(source)
                if not confirm_replacement("Replace original", f"Replace {source} with the reordered PDF?"):
                    return
                folders.check()
            except (OSError, PathDenied) as exc:
                messagebox.showerror("Could not save PDF", str(exc))
                return
            target = source
        else:
            suffix = "with text" if self.add_text else "reordered"
            target = filedialog.asksaveasfilename(initialdir=source.parent, defaultextension=".pdf",
                                                 initialfile=f"{source.stem} - {suffix}.pdf",
                                                 filetypes=[("PDF documents", "*.pdf")])
            if not target:
                return
        try:
            if self.add_text:
                result = save_added_text(self.item, target, self.labels)
                self.unsaved_text = False
            else:
                result = save_page_order(self.item, target, self.order, replace=replace)
                if replace:
                    self.open(source)
        except Exception as exc:
            messagebox.showerror("Could not save PDF", str(exc))
            return
        messagebox.showinfo("PDF saved", f"Saved to {result}")


def main():
    root = tk.Tk()
    add_text = "--add-text" in sys.argv[1:]
    correct_text = "--correct-text" in sys.argv[1:]
    window = PageEditorWindow(root, add_text=add_text, correct_text=correct_text)
    files = [arg for arg in sys.argv[1:] if arg not in ("--add-text", "--correct-text")]
    if files:
        window.open(files[0])
    root.mainloop()


if __name__ == "__main__":
    main()
