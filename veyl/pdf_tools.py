"""Page-level PDF tools. Page edits stage and verify the result before saving."""
from pathlib import Path
from pypdf import PdfReader, PdfWriter
from .editing import transform_file
from .path_policy import AccessPolicy, PathDenied, prepare_paths, safe_path, DirectoryGuard
from .permissions import RiskTier

MAX_BYTES = 100 * 1024 * 1024
MAX_PAGES = 10000


def _reader(stream):
    reader = PdfReader(stream, strict=True)
    if reader.is_encrypted:
        raise PathDenied("Encrypted PDFs are not supported yet.")
    if not 1 <= len(reader.pages) <= MAX_PAGES:
        raise PathDenied("PDF must have between 1 and 10000 pages.")
    return reader


def _check_size(path):
    if path.stat().st_size > MAX_BYTES:
        raise PathDenied("PDF exceeds the initial 100 MiB limit.")


def pdf_page_count(source):
    args = prepare_paths("pdf_page_count", {"source": source}, AccessPolicy.load())
    path = Path(args["source"])
    _check_size(path)
    with path.open("rb") as stream:
        return len(_reader(stream).pages)


def pdf_create(path, pages=1):
    from tempfile import TemporaryDirectory
    from .publication import _publish_new
    policy = AccessPolicy.load()
    target = policy.check(path, write=True)
    policy.check(target.parent, write=True)
    if target.suffix.lower() != ".pdf" or type(pages) is not int or not 1 <= pages <= MAX_PAGES:
        raise PathDenied("Specify a PDF and a valid page count.")
    folders = DirectoryGuard.for_files(target)
    with TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / "blank.pdf"
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(width=612, height=792)
        writer.write(staged)
        with staged.open("rb") as stream:
            if len(_reader(stream).pages) != pages:
                raise PathDenied("PDF verification failed.")
        policy = AccessPolicy.load()
        policy.check(target.parent, write=True)
        folders.check()
        _publish_new(safe_path(staged), policy.check(target, write=True))
    return str(target)


def _signature(page):
    return (int(page.rotation) % 360, tuple(page.mediabox))


def _export(source, destination, mode, first, last=None, angle=None, *, replace_identity=None):
    name = {"rotate": "pdf_rotate", "remove": "pdf_remove", "extract": "pdf_extract", "insert": "pdf_insert"}[mode]
    if replace_identity is None:
        args = prepare_paths(name, {"source": source, "destination": destination}, AccessPolicy.load())
    else:
        args = {"source": source, "destination": source}
    _check_size(Path(args["source"]))
    expected = []

    def transform(snapshot, output):
        _check_size(snapshot)
        with snapshot.open("rb") as stream:
            reader = _reader(stream)
            root = reader.trailer["/Root"]
            if "/AcroForm" in root or "/Perms" in root:
                raise PathDenied("Forms and certified PDFs are not supported for editing yet.")
            count = len(reader.pages)
            if mode == "insert":
                if first == -1:
                    position = count
                else:
                    position = first
                if not 0 <= position <= count or not 1 <= last <= MAX_PAGES - count:
                    raise PathDenied("Invalid insertion position or page count.")
            elif type(first) is not int or not 1 <= first <= count:
                raise PathDenied(f"Page number must be between 1 and {count}.")
            if mode == "extract":
                if type(last) is not int or not first <= last <= count:
                    raise PathDenied("Invalid inclusive page range.")
                indices = range(first - 1, last)
            elif mode == "remove":
                if count == 1:
                    raise PathDenied("Cannot remove the only page.")
                indices = [i for i in range(count) if i != first - 1]
            elif mode == "insert":
                indices = range(count)
            else:
                if type(angle) is not int or angle not in (90, 180, 270):
                    raise PathDenied("Use 90, 180 or 270 degrees clockwise.")
                indices = range(count)
            writer = PdfWriter()
            for index in indices:
                original = reader.pages[index]
                rotation, box = _signature(original)
                rotate = mode == "rotate" and index == first - 1
                expected.append(((rotation + angle) % 360 if rotate else rotation, box))
                page = writer.add_page(original)
                if rotate:
                    page.rotate(angle)
            if mode == "insert":
                box = reader.pages[max(0, position - 1)].mediabox
                for offset in range(last):
                    page = writer.insert_blank_page(width=box.width, height=box.height, index=position + offset)
                    expected.insert(position + offset, _signature(page))
            with output.open("xb") as target:
                writer.write(target)

    def validate(output):
        _check_size(output)
        with output.open("rb") as stream:
            return bool(expected) and [_signature(p) for p in _reader(stream).pages] == expected

    return transform_file(args["source"], args["destination"], transform, validate, replace_identity=replace_identity)


def replace_pdf_edit(name, args, *, request_user=None, expected_identity=None):
    """Trusted terminal entry point for explicit destructive confirmation."""
    from .editing import _check_paths
    from .permissions import confirm
    from .session import _selection_identity

    source, _ = _check_paths(args["source"], args["source"], replace=True)
    identity = _selection_identity(source)
    if expected_identity is not None and identity != expected_identity:
        raise PathDenied("Selected PDF changed before replacement approval.")
    folders = DirectoryGuard.for_files(source)
    if not confirm("replace_pdf", {"original": str(source), "edit": name, "backup": "Verified veyl-backup-* sibling copy"}, RiskTier.DESTRUCTIVE, request_user=request_user):
        return "Replacement cancelled."
    folders.check()
    mode = name.removeprefix("pdf_")
    first_key = {"insert": "position", "extract": "start"}.get(mode, "page")
    last = args.get("pages", args.get("end"))
    result = _export(source, source, mode, args[first_key], last, args.get("angle"),
                     replace_identity=identity)
    return f"Replaced: {result}"


def pdf_insert(source, destination, position, pages):
    return _export(source, destination, "insert", position, last=pages)


def pdf_rotate(source, destination, page, angle):
    return _export(source, destination, "rotate", page, angle=angle)


def pdf_remove(source, destination, page):
    return _export(source, destination, "remove", page)


def pdf_extract(source, destination, start, end):
    return _export(source, destination, "extract", start, last=end)


def _entry(fn, tier, description, **properties):
    schema = {"source": {"type": "string"}, **properties}
    return {"fn": fn, "tier": tier, "description": description,
            "input_schema": {"type": "object", "properties": schema,
                             "required": list(schema)}}


_PAGE = {"type": "integer", "minimum": 1, "maximum": MAX_PAGES}
_DEST = {"type": "string"}
PDF_TOOLS = {
    "pdf_create": {"fn": pdf_create, "tier": RiskTier.REVERSIBLE_WRITE, "description": "Create a blank PDF.",
                   "input_schema": {"type": "object", "properties": {"path": _DEST, "pages": _PAGE}, "required": ["path", "pages"]}},
    "pdf_insert": _entry(pdf_insert, RiskTier.REVERSIBLE_WRITE, "Insert blank pages in an exported copy.",
                         destination=_DEST, pages=_PAGE, position={"type":"integer","minimum":-1,"maximum":MAX_PAGES}),
    "pdf_page_count": _entry(pdf_page_count, RiskTier.READ_ONLY, "Count PDF pages."),
    "pdf_rotate": _entry(pdf_rotate, RiskTier.REVERSIBLE_WRITE, "Rotate one page clockwise in a new PDF.",
                         destination=_DEST, page=_PAGE, angle={"type": "integer", "enum": [90, 180, 270]}),
    "pdf_remove": _entry(pdf_remove, RiskTier.REVERSIBLE_WRITE, "Export a new PDF without one page.",
                         destination=_DEST, page=_PAGE),
    "pdf_extract": _entry(pdf_extract, RiskTier.REVERSIBLE_WRITE, "Export an inclusive page range.",
                          destination=_DEST, start=_PAGE, end=_PAGE),
}
