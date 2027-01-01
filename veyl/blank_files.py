"""Create genuine blank Office documents and archives, never fake binary files."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from types import MappingProxyType
import zipfile

# Unsupported structured formats cannot be created as zero-byte placeholders.
UNSUPPORTED_BLANK = frozenset({
    ".doc", ".xls", ".ppt", ".pptx", ".docm", ".xlsm", ".pptm",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".ico",
    ".mp4", ".mkv", ".avi", ".webm", ".mov", ".mp3", ".wav", ".flac", ".m4a",
    ".rar", ".7z", ".gz", ".tar", ".exe", ".dll", ".msi",
})
PACKAGE_FORMATS = MappingProxyType({
    ".docx": "blank Word document",
    ".xlsx": "blank Excel workbook",
    ".zip": "empty ZIP archive",
})


def check_creation_format(path):
    from .path_policy import PathDenied
    extension = Path(path).suffix.casefold()
    if extension in UNSUPPORTED_BLANK:
        raise PathDenied(
            f"Creating a valid {extension.upper()} file from nothing is not supported. "
            "Choose TXT, PDF, DOCX, XLSX or ZIP, or provide a source for a supported conversion. "
            "No invalid placeholder was created.")
    return extension


def describe_creation(path):
    ext = Path(path).suffix.casefold()
    if ext == ".pdf":
        return "blank PDF (one page)"
    return PACKAGE_FORMATS.get(ext, "empty file")


def _write_blank(path, extension):
    if extension == ".docx":
        from docx import Document
        Document().save(path)
    elif extension == ".xlsx":
        from openpyxl import Workbook
        book = Workbook()
        try:
            book.save(path)
        finally:
            book.close()
    elif extension == ".zip":
        with zipfile.ZipFile(path, "x"):
            pass
    else:
        raise ValueError("Unsupported blank package.")


def _verify_blank(path, extension):
    if extension == ".docx":
        from docx import Document
        doc = Document(path)
        return not any(p.text for p in doc.paragraphs) and not doc.tables
    if extension == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True)
        try:
            return len(book.worksheets) == 1 and not any(
                value is not None for row in book.active.iter_rows(values_only=True) for value in row)
        finally:
            book.close()
    if extension == ".zip":
        with zipfile.ZipFile(path, "r") as archive:
            return not archive.namelist()
    return False


def create_blank_package(target):
    """Stage, reopen and validate the generated file before no-replace publication."""
    from .path_policy import AccessPolicy, DirectoryGuard, PathDenied, file_identity, prepare_paths, safe_path
    from .publication import _publish_new
    policy = AccessPolicy.load()
    target = Path(prepare_paths("create_file", {"path": str(target)}, policy)["path"])
    policy.check(target.parent, write=True)
    extension = check_creation_format(target)
    if extension not in PACKAGE_FORMATS:
        raise PathDenied("Unsupported blank package.")
    folders = DirectoryGuard.for_files(target)

    with TemporaryDirectory(prefix=".veyl-create-", dir=target.parent) as directory:
        stage = safe_path(Path(directory))
        stage_guard = DirectoryGuard.capture(stage)
        staged = stage / ("blank" + extension)
        _write_blank(staged, extension)
        staged = safe_path(staged)
        fingerprint = file_identity(staged)
        if not _verify_blank(staged, extension):
            raise PathDenied("The generated file failed format verification.")
        if file_identity(staged) != fingerprint:
            raise PathDenied("The generated file changed during verification.")
        with staged.open("r+b") as stream:
            stream.flush()
            os.fsync(stream.fileno())
        policy = AccessPolicy.load()
        if Path(prepare_paths("create_file", {"path": str(target)}, policy)["path"]) != target:
            raise PathDenied("The approved destination changed.")
        policy.check(target.parent, write=True)
        folders.check()
        stage_guard.check()
        if file_identity(staged) != fingerprint:
            raise PathDenied("The generated file changed before saving.")
        _publish_new(staged, target)
    return str(target)
