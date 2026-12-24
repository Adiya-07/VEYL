"""Explicit format-pair registry; conversions never overwrite their input."""
from pathlib import Path
from types import MappingProxyType

from .editing import _check_paths, transform_file
from .images import inspect_image, convert_image, photos_to_pdf
from .path_policy import AccessPolicy, PathDenied, DirectoryGuard
from .permissions import confirm, RiskTier
from .documents import PAIRS as DOCUMENT_PAIRS, convert_document
from .session import _selection_identity
from .media import PAIRS as MEDIA_PAIRS, transform_media

_ALIASES = {"jpg": "jpeg", "tif": "tiff"}
_IMAGE_FORMATS = ("png", "jpeg", "webp", "bmp", "tiff")


def format_name(value):
    name = value.lower().lstrip(".")
    return _ALIASES.get(name, name)


def _image(source, target):
    return convert_image(source, target)


def _pdf(source, target):
    return photos_to_pdf([source], target)


# Static, trusted adapters only. Never accept commands or code from the model.
ROUTES = MappingProxyType({
    **{(a, b): _image for a in _IMAGE_FORMATS for b in _IMAGE_FORMATS if a != b},
    **{(a, "pdf"): _pdf for a in _IMAGE_FORMATS},
    **{pair: convert_document for pair in DOCUMENT_PAIRS},
    **{pair: transform_media for pair in MEDIA_PAIRS},
})


def conversion_help(source, target_format=None):
    name = format_name(Path(source).suffix)
    if not name:
        return ("The input filename has no extension, so VEYL cannot identify its format. "
                "Only an empty extensionless file can become a blank PDF. For a nonempty file, "
                "specify its actual format using the correct filename extension; don't just rename it to .pdf.")
    if target_format and name == target_format:
        return f"The file is already in {name.upper()} format. Use a copy command if you want another copy."
    available = sorted(b for a, b in ROUTES if a == name)
    if not available:
        return (f"The .{name} input format is not supported for conversion. "
                "Choose a supported source file; the original is unchanged.")
    requested = f"Can't convert .{name} to .{target_format}. " if target_format else ""
    return requested + f"Supported output formats for .{name}: {', '.join(available)}."


def supported_targets(source):
    name = format_name(Path(source).suffix)
    if not name:
        # GUI discovery must not inspect an unapproved path.
        try:
            path = AccessPolicy.load().check(source)
            return ("pdf",) if _selection_identity(path)[2] == 0 else ()
        except (OSError, ValueError, TypeError):
            return ()
    return tuple(sorted(b for a, b in ROUTES if a == name))


def _empty_pdf(source, target, identity):
    from pypdf import PdfReader, PdfWriter

    def transform(snapshot, output):
        if snapshot.stat().st_size != 0:
            raise PathDenied("The source is no longer empty. Conversion refused.")
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.write(output)

    def validate(output):
        with output.open("rb") as stream:
            reader = PdfReader(stream, strict=True)
            return not reader.is_encrypted and len(reader.pages) == 1

    return transform_file(source, target, transform, validate, source_identity=identity)


def convert_file(source, destination, *, request_user=None):
    source, target = _check_paths(source, destination)
    pair = (format_name(source.suffix), format_name(target.suffix))
    adapter = ROUTES.get(pair)
    empty_pdf = pair == ("", "pdf")
    if empty_pdf:
        item = _selection_identity(source)
        if item[2] != 0:
            raise PathDenied(conversion_help(source, pair[1]))
    elif adapter is None:
        raise PathDenied(conversion_help(source, pair[1]))
    document = pair in DOCUMENT_PAIRS
    media = pair in MEDIA_PAIRS
    if not empty_pdf:
        item = _selection_identity(source) if document or media else inspect_image(source)
    folders = DirectoryGuard.for_files(source, target)
    if not confirm("convert_file", {"source": str(source), "destination": str(target),
                                   "format": pair[1], "original": "preserved",
                                   "note": ("Empty source; create one blank PDF page." if empty_pdf else
                                            "Text/data only; formatting may be lost." if document else
                                            "Primary video/audio streams; re-encoded copy." if media else "Image copy")},
                   RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return None
    folders.check()
    # Adapters recheck permissions, identity and output availability.
    if empty_pdf:
        return _empty_pdf(source, target, item)
    return adapter(source, target, pair, item) if document or media else adapter(item, target)
