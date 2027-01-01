"""Photos to PDF and proportional image resizing."""
import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from .images import inspect_image, photos_to_pdf, preview_image, resize_image
from .path_policy import DEFAULT_WORKSPACE, DirectoryGuard

_IMAGE_FILES = [("Images", "*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff")]


class ImageWindow:
    def __init__(self, root, *, resize=False):
        self.root = root
        self.resize = resize
        self.items = []
        self.picture = None
        self.width = tk.StringVar()
        root.title("VEYL • Resize Image" if resize else "VEYL • Photos to PDF")
        panel = ttk.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Button(panel, text="Choose image…" if resize else "Add photos…", command=self.browse).pack(anchor="w")
        self.files = tk.Listbox(panel, height=4, width=46, exportselection=False)
        self.files.pack(fill="x", pady=8)
        self.files.bind("<<ListboxSelect>>", lambda _: self.preview())
        controls = ttk.Frame(panel)
        controls.pack(fill="x")
        if resize:
            ttk.Label(controls, text="New width in pixels").pack(side="left")
            ttk.Entry(controls, textvariable=self.width, width=9).pack(side="left", padx=6)
        else:
            ttk.Button(controls, text="Move up", command=lambda: self.move(-1)).pack(side="left")
            ttk.Button(controls, text="Move down", command=lambda: self.move(1)).pack(side="left")
            ttk.Button(controls, text="Remove", command=self.remove).pack(side="left")
        self.preview_label = ttk.Label(panel, anchor="center")
        self.preview_label.pack(fill="both", expand=True, pady=8)
        self.status = ttk.Label(panel)
        self.status.pack(pady=3)
        self.save_button = ttk.Button(panel, text="Save a copy…" if resize else "Save PDF…",
                                      state="disabled", command=self.save)
        self.save_button.pack(anchor="e")

    def browse(self):
        if self.resize:
            file = filedialog.askopenfilename(parent=self.root, initialdir=DEFAULT_WORKSPACE, filetypes=_IMAGE_FILES)
            files = [file] if file else []
        else:
            files = filedialog.askopenfilenames(parent=self.root, initialdir=DEFAULT_WORKSPACE, filetypes=_IMAGE_FILES)
        if files:
            self.add(files)

    def add(self, files):
        try:
            new = [inspect_image(Path(file)) for file in files]
        except Exception as exc:
            messagebox.showerror("Could not open image", str(exc), parent=self.root)
            return
        if not new:
            return
        if self.resize:
            self.items = new[:1]
            self.width.set(str(new[0][2][0]))
        else:
            self.items.extend(new)
        self.refresh(len(self.items) - 1)

    def selected(self):
        selected = self.files.curselection()
        return selected[0] if selected else None

    def refresh(self, index):
        self.files.delete(0, "end")
        for path, _, (width, height) in self.items:
            self.files.insert("end", f"{path.name} · {width} × {height}")
        if self.items:
            self.files.selection_set(index)
            self.files.see(index)
        self.save_button.configure(state="normal" if self.items else "disabled")
        self.preview()

    def move(self, step):
        index = self.selected()
        if index is not None and 0 <= index + step < len(self.items):
            self.items.insert(index + step, self.items.pop(index))
            self.refresh(index + step)

    def remove(self):
        index = self.selected()
        if index is not None:
            self.items.pop(index)
            self.refresh(min(index, len(self.items) - 1))

    def preview(self):
        index = self.selected()
        self.picture = None
        self.preview_label.configure(image="")
        self.status.configure(text="")
        if index is None:
            return
        try:
            with preview_image(self.items[index]) as image:
                self.picture = ImageTk.PhotoImage(image, master=self.root)
            self.preview_label.configure(image=self.picture)
        except Exception as exc:
            self.status.configure(text=str(exc))

    def save(self):
        source = self.items[0][0]
        try:
            width = int(self.width.get()) if self.resize else None
        except ValueError:
            messagebox.showerror("Check the width", "Enter a whole number of pixels.", parent=self.root)
            return
        suggested = f"{source.stem} - resized.png" if self.resize else "Photos.pdf"
        target = filedialog.asksaveasfilename(parent=self.root, initialdir=source.parent,
                                            initialfile=suggested,
                                            defaultextension=".png" if self.resize else ".pdf",
                                            filetypes=_IMAGE_FILES if self.resize else [("PDF documents", "*.pdf")])
        if not target:
            return
        try:
            folders = DirectoryGuard.for_files(*(item[0] for item in self.items), target)
            if self.resize:
                if os.environ.get("VEYL_CONFIRM_FILES", "0") != "0" and not messagebox.askyesno("Confirm resize", f"Resize to {width} pixels wide?\nSave to {target}?", parent=self.root):
                    return
                folders.check()
                result = resize_image(self.items[0], target, width)
            else:
                order = "\n".join(f"{i}. {item[0]}" for i, item in enumerate(self.items, 1))
                if os.environ.get("VEYL_CONFIRM_FILES", "0") != "0" and not messagebox.askyesno("Confirm photo order", f"{order}\n\nSave to {target}?", parent=self.root):
                    return
                folders.check()
                result = photos_to_pdf(self.items, target)
        except Exception as exc:
            messagebox.showerror("Could not save", str(exc), parent=self.root)
            return
        messagebox.showinfo("Saved", str(result), parent=self.root)
