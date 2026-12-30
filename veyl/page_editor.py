"""Validated PDF exports for visual page editing."""
from contextlib import ExitStack
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from .editing import transform_file
from .path_policy import AccessPolicy, PathDenied
from .pdf_assembly import _open_snapshot, _write_pages, stage_rearrange
from .pdf_tools import _check_size, _reader, _signature
from .session import _selection_identity


def _export(item, destination, transform, validate, *, replace=False):
    source, identity, _ = item
    destination = Path(destination)
    if destination.suffix.lower() != ".pdf":
        raise PathDenied("Choose a PDF filename.")
    if _selection_identity(AccessPolicy.load().check(source)) != identity:
        raise PathDenied("The selected PDF changed. Open it again.")
    return transform_file(source, destination, transform, validate, source_identity=identity,
                          replace_identity=identity if replace else None)


def save_page_order(item, destination, order, *, replace=False):
    order = tuple(order)

    def transform(snapshot, output):
        stage_rearrange(snapshot, output, order)

    def validate(output):
        with output.open("rb") as stream:
            return len(_reader(stream).pages) == len(order)

    return _export(item, destination, transform, validate, replace=replace)


def save_bulk_pages(item, destination, operation, *, page_numbers=(), angle=None):
    """Apply a bounded page operation and publish a verified PDF copy."""
    page_numbers = tuple(page_numbers)
    count = item[2]
    if (operation not in ("rotate", "remove", "extract")
            or (operation == "rotate" and angle not in (90, 180, 270))
            or (operation != "rotate" and not page_numbers)
            or len(set(page_numbers)) != len(page_numbers)
            or any(type(page) is not int or not 1 <= page <= count for page in page_numbers)):
        raise PathDenied("Specify valid, unique page numbers or a supported rotation.")
    if operation == "remove" and len(page_numbers) == count:
        raise PathDenied("Keep at least one page in the PDF.")

    def transform(snapshot, output):
        with ExitStack() as stack:
            pages = _open_snapshot(stack, snapshot).pages
            if operation == "rotate":
                for page in pages:
                    page.rotate(angle)
                selected = pages
            elif operation == "extract":
                selected = (pages[i - 1] for i in page_numbers)
            else:
                removed = set(page_numbers)
                selected = (page for i, page in enumerate(pages, 1) if i not in removed)
            _write_pages(output, selected)

    expected = {"rotate": count, "remove": count - len(page_numbers), "extract": len(page_numbers)}[operation]

    def validate(output):
        with output.open("rb") as stream:
            return len(_reader(stream).pages) == expected

    return _export(item, destination, transform, validate)


def text_bytes(text):
    """Helvetica's WinAnsi encoding supports common Western text."""
    if not isinstance(text, str) or not text.strip() or any(ord(c) < 32 for c in text):
        raise PathDenied("Enter one line of text.")
    try:
        return text.encode("cp1252")
    except UnicodeEncodeError as exc:
        raise PathDenied("This font cannot display one or more of those characters.") from exc


def _text_overlay(page, labels):
    box = page.cropbox
    left, bottom, right, top = map(float, box)
    width, height = right - left, top - bottom
    rotation = page.rotation % 360
    if rotation not in (0, 90, 180, 270) or width <= 0 or height <= 0:
        raise PathDenied("This page has unsupported dimensions or rotation.")
    display_width, display_height = (height, width) if rotation in (90, 270) else (width, height)
    a, b, c, d, e, f = {
        0: (1, 0, 0, 1, left, bottom),
        90: (0, 1, -1, 0, right, bottom),
        180: (-1, 0, 0, -1, right, top),
        270: (0, -1, 1, 0, left, top),
    }[rotation]
    writer = PdfWriter()
    overlay = writer.add_blank_page(width=display_width, height=display_height)
    font = DictionaryObject({NameObject(key): NameObject(value) for key, value in {
        "/Type": "/Font", "/Subtype": "/Type1", "/BaseFont": "/Helvetica",
        "/Encoding": "/WinAnsiEncoding",
    }.items()})
    overlay[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/VEYLText"): font})
    })
    commands = []
    for x, y, text in labels:
        encoded = text_bytes(text)
        if not 0 <= x < 1 or not 0 <= y < 1:
            raise PathDenied("Place text inside the page preview.")
        px = x * display_width
        py = (1 - y) * display_height - 12
        if py < 3 or px + 12 * len(encoded) > display_width:
            raise PathDenied("Move the text inward or shorten it so it fits the page.")
        commands.append(f"BT /VEYLText 12 Tf 0 g 1 0 0 1 {px:.3f} {py:.3f} Tm <{encoded.hex()}> Tj ET")
    content = DecodedStreamObject()
    content.set_data("\n".join(commands).encode("ascii"))
    overlay[NameObject("/Contents")] = content
    page.merge_transformed_page(overlay, (a, b, c, d, e, f))


def save_added_text(item, destination, labels, *, heading=False):
    if not labels:
        raise PathDenied("Add text before saving.")
    expected = []

    def transform(snapshot, output):
        with ExitStack() as stack:
            reader = _open_snapshot(stack, snapshot)
            writer = PdfWriter(clone_from=reader)
            for page_number, entries in labels.items():
                if not 1 <= page_number <= len(writer.pages):
                    raise PathDenied("Choose a page in this PDF.")
                page = writer.pages[page_number - 1]
                if heading:
                    if page.rotation % 360 or tuple(page.cropbox) != tuple(page.mediabox):
                        raise PathDenied("Use the visual Add Text editor for rotated or cropped pages.")
                    # Expand the page instead of covering existing text.
                    top = float(page.mediabox.top) + 40
                    page.mediabox.top = page.cropbox.top = top
                    entries = [(x, 12 / float(page.cropbox.height), text) for x, _, text in entries]
                _text_overlay(page, entries)
            expected.extend(_signature(page) for page in writer.pages)
            with output.open("xb") as stream:
                writer.write(stream)

    def validate(output):
        _check_size(output)
        with output.open("rb") as stream:
            pages = _reader(stream).pages
            if [_signature(page) for page in pages] != expected:
                return False
            # Match operands from the saved content streams, independent of text layout.
            for page_number, entries in labels.items():
                contents = pages[page_number - 1].get_contents()
                if contents is None:
                    return False
                strings = [getattr(args[0], "original_bytes", b"") for args, op in contents.operations
                           if op == b"Tj"]
                if any(text_bytes(text) not in strings for _, _, text in entries):
                    return False
            return True

    return _export(item, destination, transform, validate)
