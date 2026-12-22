"""Explicit format-pair registry; conversions never overwrite their input."""
from pathlib import Path
from types import MappingProxyType

from .editing import _check_paths
from .images import inspect_image, convert_image, photos_to_pdf
from .path_policy import PathDenied, DirectoryGuard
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


def supported_targets(source):
    name = format_name(Path(source).suffix)
    return tuple(sorted(b for a, b in ROUTES if a == name))


def convert_file(source, destination, *, request_user=None):
    source, target = _check_paths(source, destination)
    pair = (format_name(source.suffix), format_name(target.suffix))
    adapter = ROUTES.get(pair)
    if adapter is None:
        raise PathDenied(f"Unsupported conversion: {pair[0]} to {pair[1]}.")
    document = pair in DOCUMENT_PAIRS
    media = pair in MEDIA_PAIRS
    item = _selection_identity(source) if document or media else inspect_image(source)
    folders = DirectoryGuard.for_files(source, target)
    if not confirm("convert_file", {"source": str(source), "destination": str(target),
                                   "format": pair[1], "original": "preserved",
                                   "note": "Text/data only; formatting may be lost." if document else "Primary video/audio streams; re-encoded copy." if media else "Image copy"},
                   RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return None
    folders.check()
    # Adapters recheck permissions, identity and output availability.
    return adapter(source, target, pair, item) if document or media else adapter(item, target)
