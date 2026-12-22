"""Local single-frame image transformations with verified copy export."""
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from .editing import transform_file
from .path_policy import AccessPolicy, PathDenied, safe_path
from .pdf_assembly import recheck_selection, selection_state
from .pdf_tools import _check_size, _reader
from .publication import _publish_new
from .session import _selection_identity

_FORMATS = {".png": "PNG", ".jpeg": "JPEG", ".jpg": "JPEG", ".webp": "WEBP",
            ".bmp": "BMP", ".tiff": "TIFF", ".tif": "TIFF"}
_MAX_PIXELS = 24_000_000


def inspect_image(value):
    path = AccessPolicy.load().check(value)
    identity = _selection_identity(path)
    picture = _read_image(path)
    try:
        if _selection_identity(path) != identity:
            raise PathDenied("The photo changed. Select it again.")
        return path, identity, picture.size
    finally:
        picture.close()


def _read_image(path):
    with Image.open(path) as image:
        if image.format not in _FORMATS.values() or getattr(image, "n_frames", 1) != 1:
            raise PathDenied("Choose a supported single-frame image (PNG, JPEG, WebP, BMP or TIFF).")
        if image.width * image.height > _MAX_PIXELS:
            raise PathDenied("The image exceeds the 24-megapixel limit.")
        return ImageOps.exif_transpose(image)


def _rgb(image):
    with image.convert("RGBA") as rgba:
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
    return rgb


def resize_image(item, destination, width):
    source, identity, (old_width, old_height) = item
    file_format = _FORMATS.get(Path(destination).suffix.lower())
    if not file_format or type(width) is not int or not 1 <= width <= 10000:
        raise PathDenied("Choose a supported image format and a width from 1 to 10000 pixels.")
    height = max(1, round(old_height * width / old_width))
    if width * height > _MAX_PIXELS:
        raise PathDenied("The resized image would exceed the 24-megapixel limit.")

    def transform(snapshot, output):
        with _read_image(snapshot) as image:
            with image.resize((width, height), Image.Resampling.LANCZOS) as resized:
                if file_format in {"JPEG", "BMP"}:
                    with _rgb(resized) as rgb:
                        rgb.save(output, format=file_format)
                else:
                    resized.save(output, format=file_format)

    def validate(output):
        with Image.open(output) as image:
            if image.size != (width, height) or image.format != file_format:
                return False
            image.verify()
            return True

    return transform_file(source, destination, transform, validate, source_identity=identity)


def photos_to_pdf(items, destination):
    if not 1 <= len(items) <= 30 or Path(destination).suffix.lower() != ".pdf":
        raise PathDenied("Choose up to 30 photos and a new PDF filename.")
    if sum(width * height for _, _, (width, height) in items) > _MAX_PIXELS:
        raise PathDenied("Choose photos totaling at most 24 megapixels.")
    state = selection_state([path for path, _, _ in items], [destination])
    inputs, (target,), _ = state
    if inputs != tuple((path, identity) for path, identity, _ in items):
        raise PathDenied("A photo changed. Select it again.")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".veyl-photos-") as folder:
        pdf = Path(folder) / "photos.pdf"
        images = []
        try:
            for path, identity in inputs:
                if _selection_identity(AccessPolicy.load().check(path)) != identity:
                    raise PathDenied("A photo changed. Select it again.")
                with _read_image(path) as photo:
                    images.append(_rgb(photo))
            images[0].save(pdf, "PDF", resolution=72, save_all=True, append_images=images[1:])
        finally:
            for image in images:
                image.close()
        _check_size(pdf)
        with pdf.open("rb") as stream:
            actual = [(page.mediabox.width, page.mediabox.height) for page in _reader(stream).pages]
        if actual != [size for _, _, size in items]:
            raise PathDenied("The exported PDF pages failed verification.")
        recheck_selection(state)
        _publish_new(safe_path(pdf), target)
    return target


def preview_image(item):
    path, identity, _ = item
    if _selection_identity(AccessPolicy.load().check(path)) != identity:
        raise PathDenied("The photo changed. Select it again.")
    picture = _read_image(path)
    picture.thumbnail((320, 220))
    return picture

def convert_image(item, destination):
    """Change encoding without resizing; JPEG/BMP flatten transparency to white."""
    source, identity, size = item
    file_format = _FORMATS.get(Path(destination).suffix.lower())
    if not file_format:
        raise PathDenied("Unsupported image output format.")

    def transform(snapshot, output):
        with _read_image(snapshot) as image:
            # Detect mismatched extensions instead of trusting a renamed file.
            with Image.open(snapshot) as original:
                if original.format != _FORMATS.get(source.suffix.lower()):
                    raise PathDenied("Input extension does not match its image format.")
            if file_format in {"JPEG", "BMP"}:
                with _rgb(image) as rgb:
                    rgb.save(output, format=file_format)
            else:
                with image.convert("RGBA") as rgba:
                    options = {"lossless": True} if file_format == "WEBP" else {}
                    rgba.save(output, format=file_format, **options)

    def validate(output):
        with Image.open(output) as image:
            if image.size != size or image.format != file_format:
                return False
            image.load()
            return True

    return transform_file(source, destination, transform, validate, source_identity=identity)


def edit_image(item, destination, operation, *, box=None):
    """Explicit crop, clockwise rotation or flip, always exporting a new file."""
    source, identity, (width, height) = item
    file_format = _FORMATS.get(Path(destination).suffix.lower())
    methods = {"rotate90": Image.Transpose.ROTATE_270,
               "rotate180": Image.Transpose.ROTATE_180,
               "rotate270": Image.Transpose.ROTATE_90,
               "flip_horizontal": Image.Transpose.FLIP_LEFT_RIGHT,
               "flip_vertical": Image.Transpose.FLIP_TOP_BOTTOM}
    if not file_format or operation not in {*methods, "crop"}:
        raise PathDenied("Unsupported image edit or output format.")
    if operation == "crop":
        if (not isinstance(box, (list, tuple)) or len(box) != 4
                or any(type(n) is not int for n in box)):
            raise PathDenied("Specify four integer crop coordinates.")
        left, top, right, bottom = box
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise PathDenied("Crop must be inside the image.")
        size = (right - left, bottom - top)
    else:
        size = (height, width) if operation in {"rotate90", "rotate270"} else (width, height)

    def transform(snapshot, output):
        with _read_image(snapshot) as image:
            with (image.crop(box) if operation == "crop" else image.transpose(methods[operation])) as edited:
                if file_format in {"JPEG", "BMP"}:
                    with _rgb(edited) as rgb:
                        rgb.save(output, format=file_format)
                else:
                    with edited.convert("RGBA") as rgba:
                        rgba.save(output, format=file_format)

    def validate(output):
        with Image.open(output) as image:
            if image.size != size or image.format != file_format:
                return False
            image.load()
            return True

    return transform_file(source, destination, transform, validate, source_identity=identity)

def compress_image(item, destination, quality):
    """Lossy JPEG/WebP compression; export only a smaller verified copy."""
    source, identity, size = item
    fmt = _FORMATS.get(Path(destination).suffix.lower())
    if fmt not in {"JPEG", "WEBP"} or type(quality) is not int or not 1 <= quality <= 95:
        raise PathDenied("Use JPEG or WebP and quality 1 through 95.")

    def transform(snapshot, output):
        with _read_image(snapshot) as image:
            if fmt == "JPEG":
                with _rgb(image) as rgb:
                    rgb.save(output, format=fmt, quality=quality, optimize=True)
            else:
                with image.convert("RGBA") as rgba:
                    rgba.save(output, format=fmt, quality=quality)
        if output.stat().st_size >= identity[2]:
            raise PathDenied("Compression did not produce a smaller copy.")

    def validate(output):
        with Image.open(output) as image:
            if image.format != fmt or image.size != size:
                return False
            image.load()
            return True

    return transform_file(source, destination, transform, validate, source_identity=identity)
