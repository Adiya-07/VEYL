"""Lossless PDF stream compression with a size check before publication."""
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256

from pypdf import PdfWriter
from pypdf.generic import NameObject

from .page_editor import _export
from .pdf_assembly import _open_snapshot
from .pdf_tools import _check_size, _reader, _signature


@dataclass(frozen=True)
class CompressionResult:
    path: str | None
    original_bytes: int
    candidate_bytes: int
    status: str


class _SkipSave(Exception):
    """Stop the editing transaction after comparing the candidate's size."""


def format_size(size):
    if size < 1024:
        return f"{size:,} bytes"
    if size < 1024 * 1024:
        return f"{size / 1024:,.1f} KiB"
    return f"{size / (1024 * 1024):,.2f} MiB"


def _page_identity(page, contents):
    digest = sha256(contents.get_data()).digest() if contents is not None else None
    return _signature(page), tuple(page.cropbox), digest


def compress_pdf(item, destination, confirm):
    original_size = candidate_size = 0
    pages_before = []

    def transform(snapshot, output):
        nonlocal original_size
        original_size = snapshot.stat().st_size
        with ExitStack() as stack:
            reader = _open_snapshot(stack, snapshot)
            writer = PdfWriter(clone_from=reader)
            for page in writer.pages:
                contents = page.get_contents()
                pages_before.append(_page_identity(page, contents))
                if contents is not None:
                    # Assign a fresh stream so shared source streams keep their references.
                    page[NameObject("/Contents")] = writer._add_object(contents.flate_encode(level=9))
            writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
            with output.open("xb") as stream:
                writer.write(stream)

    def validate(output):
        nonlocal candidate_size
        _check_size(output)
        with output.open("rb") as stream:
            pages = [_page_identity(page, page.get_contents()) for page in _reader(stream).pages]
        if pages != pages_before:
            return False
        candidate_size = output.stat().st_size
        if candidate_size >= original_size:
            raise _SkipSave("already optimized")
        if not confirm(original_size, candidate_size):
            raise _SkipSave("cancelled")
        return True

    try:
        path = _export(item, destination, transform, validate)
    except _SkipSave as exc:
        return CompressionResult(None, original_size, candidate_size, str(exc))
    return CompressionResult(path, original_size, candidate_size, "saved")
