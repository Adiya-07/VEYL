"""Conservative corrections of a single visible word in a PDF page."""
import re
from contextlib import ExitStack

from pypdf import PdfWriter
from pypdf._codecs.core_font_metrics import CORE_FONT_METRICS
from pypdf.generic import ArrayObject, ByteStringObject, DecodedStreamObject, NameObject, NumberObject

from .page_editor import _export
from .path_policy import PathDenied
from .pdf_assembly import _open_snapshot
from .pdf_tools import _check_size, _reader, _signature


def _word_pattern(word):
    return re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)")


def _glyph_width(page, font_name, word):
    font = page["/Resources"]["/Font"][font_name].get_object()
    metrics = CORE_FONT_METRICS.get(str(font.get("/BaseFont", "")).lstrip("/"))
    if (not metrics or font.get("/Subtype") != "/Type1"
            or font.get("/Encoding") not in (None, "/WinAnsiEncoding", "/StandardEncoding")
            or any(key in font for key in ("/Widths", "/FontDescriptor", "/ToUnicode"))):
        raise PathDenied("This word uses a font VEYL cannot safely edit yet.")
    return sum(metrics.character_widths[c] for c in word)


def _replace_word(writer, page, original, replacement):
    pattern = _word_pattern(original)
    if len(pattern.findall(page.extract_text())) != 1:
        raise PathDenied("The selected page must contain exactly one match for the original word.")
    contents = page.get_contents()
    if contents is None:
        raise PathDenied("This page has no editable text.")
    fonts = [None]
    candidates = []
    for index, (args, operator) in enumerate(contents.operations):
        if operator == b"q":
            fonts.append(fonts[-1])
        elif operator == b"Q":
            if len(fonts) == 1:
                raise PathDenied("This page uses an unsupported drawing structure.")
            fonts.pop()
        elif operator == b"Tf":
            fonts[-1] = args[0]
        elif operator in (b"Tc", b"Tw", b"Tr") and args[0] != 0:
            raise PathDenied("This page uses text spacing or styling VEYL cannot safely edit yet.")
        elif operator == b"Tj":
            raw = getattr(args[0], "original_bytes", args[0])
            if not isinstance(raw, bytes) or not raw.isascii():
                continue
            matches = list(pattern.finditer(raw.decode("ascii")))
            candidates.extend((index, raw, match.span(), fonts[-1]) for match in matches)
    if len(candidates) != 1 or candidates[0][3] is None:
        raise PathDenied("The word is part of a text structure VEYL cannot safely edit yet.")
    index, raw, (start, stop), font = candidates[0]
    remaining = _glyph_width(page, font, original) - _glyph_width(page, font, replacement)
    if remaining < 0:
        raise PathDenied("The new word is wider than the original. Choose a shorter correction.")
    prefix = raw[:start] + replacement.encode("ascii")
    suffix = raw[stop:]
    if remaining:
        # PDF TJ spacing is subtracted from the text position, in 1/1000 em.
        pieces = ArrayObject([ByteStringObject(prefix), NumberObject(-remaining)])
        if suffix:
            pieces.append(ByteStringObject(suffix))
        contents.operations[index] = ([pieces], b"TJ")
    else:
        contents.operations[index] = ([ByteStringObject(prefix + suffix)], b"Tj")

    # Assign a fresh stream so another page sharing the old object keeps its text.
    corrected = DecodedStreamObject()
    corrected.set_data(contents.get_data())
    page[NameObject("/Contents")] = writer._add_object(corrected)


def save_text_correction(item, destination, page_number, original, replacement):
    if any(re.fullmatch(r"[A-Za-z0-9]+", word) is None for word in (original, replacement)):
        raise PathDenied("Enter a single word or number using English letters and digits.")
    if original == replacement:
        raise PathDenied("Enter a different replacement.")
    expected_pages = []
    expected_count = None
    replacement_pattern = _word_pattern(replacement)

    def transform(snapshot, output):
        nonlocal expected_count
        with ExitStack() as stack:
            reader = _open_snapshot(stack, snapshot)
            if type(page_number) is not int or not 1 <= page_number <= len(reader.pages):
                raise PathDenied("Select a page in this PDF.")
            writer = PdfWriter(clone_from=reader)
            page = writer.pages[page_number - 1]
            expected_count = len(replacement_pattern.findall(page.extract_text())) + 1
            _replace_word(writer, page, original, replacement)
            expected_pages.extend(_signature(page) for page in writer.pages)
            writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
            with output.open("xb") as stream:
                writer.write(stream)

    def validate(output):
        _check_size(output)
        with output.open("rb") as stream:
            pages = _reader(stream).pages
            if [_signature(page) for page in pages] != expected_pages:
                return False
            text = pages[page_number - 1].extract_text()
            return (not _word_pattern(original).search(text)
                    and len(replacement_pattern.findall(text)) == expected_count)

    return _export(item, destination, transform, validate)
