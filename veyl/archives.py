"""Bounded ZIP creation, inspection and extraction with copy-only publication."""
import ctypes
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

from .path_policy import AccessPolicy, PathDenied, safe_path, DirectoryGuard
from .permissions import confirm, RiskTier
from .publication import _publish_new
from .session import _selection_identity

MAX_FILES = 1000
MAX_BYTES = 128 * 1024 * 1024
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.I)


def _parts(name):
    parts = name.removesuffix("/").split("/")
    if (not parts or len(parts) > 32 or len(name) > 1024
            or any(not p or p in {".", ".."} or p.endswith((" ", "."))
                   or _RESERVED.match(p) or len(p) > 240
                   or any(ord(c) < 32 or c in '<>:"\\|?*' for c in p)
                   for p in parts)):
        raise PathDenied("Unsafe ZIP member name.")
    return tuple(parts)


def _manifest(archive):
    entries = archive.infolist()
    if len(entries) > MAX_FILES or sum(e.file_size for e in entries) > MAX_BYTES:
        raise PathDenied("ZIP exceeds file count or expanded size limit.")
    seen = {}
    explicit = set()
    result = []
    for entry in entries:
        parts = _parts(entry.orig_filename)
        mode = entry.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if (entry.flag_bits & 1 or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                or kind not in {0, stat.S_IFREG, stat.S_IFDIR} or entry.external_attr & 0x400
                or (kind == stat.S_IFDIR and not entry.is_dir())
                or (kind == stat.S_IFREG and entry.is_dir())
                or (entry.is_dir() and entry.file_size)):
            raise PathDenied("Encrypted, linked or special ZIP members are unsupported.")
        for n in range(1, len(parts) + 1):
            prefix = parts[:n]
            key = tuple(p.casefold() for p in prefix)
            directory = n < len(parts) or entry.is_dir()
            previous = seen.get(key)
            if previous is not None and previous != (prefix, directory):
                raise PathDenied("Conflicting ZIP member paths.")
            seen[key] = (prefix, directory)
        key = tuple(p.casefold() for p in parts)
        if key in explicit:
            raise PathDenied("Duplicate ZIP member.")
        explicit.add(key)
        result.append((entry, parts))
    return result


def _archive_source(path):
    path = AccessPolicy.load().check(path)
    identity = _selection_identity(path)
    if path.suffix.lower() != ".zip" or identity[2] > MAX_BYTES:
        raise PathDenied("Choose a ZIP file up to 128 MiB.")
    return path, identity


def _check_source(path, identity):
    if AccessPolicy.load().check(path) != path or _selection_identity(path) != identity:
        raise PathDenied("Source changed; select it again.")


def inspect_zip(source):
    source, identity = _archive_source(source)
    with zipfile.ZipFile(source) as archive:
        result = [(e.filename, e.file_size) for e, _ in _manifest(archive)]
    _check_source(source, identity)
    return result


def _target(path):
    policy = AccessPolicy.load()
    target = policy.check(path, write=True)
    policy.check(target.parent, write=True)
    if target.exists() or not target.parent.is_dir():
        raise PathDenied("Choose a new destination in an existing approved directory.")
    return target


def _publish_directory(source, target):
    # Windows rename refuses replacement. Linux renameat2 provides the same
    # no-replace guarantee, including collisions with empty directories.
    if os.name == "nt":
        os.rename(source, target)
    elif sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise PathDenied("Atomic directory publication unavailable.")
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                           ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(target))
    else:
        raise PathDenied("Safe ZIP extraction currently supports Windows and Linux.")


def extract_zip(source, destination, *, request_user=None):
    source, identity = _archive_source(source)
    target = _target(destination)
    if source == target:
        raise PathDenied("Choose a new output directory.")
    entries = inspect_zip(source)
    folders = DirectoryGuard.for_files(source, target)
    if not confirm("extract_zip", {"source": str(source), "destination": str(target),
                                  "entries": len(entries), "expanded_bytes": sum(n for _, n in entries)},
                   RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return None
    folders.check()
    _check_source(source, identity)
    _target(target)
    with tempfile.TemporaryDirectory(prefix=".veyl-zip-", dir=target.parent) as tmp:
        stage = Path(tmp) / "contents"
        stage.mkdir()
        snapshot = Path(tmp) / "source.zip"
        shutil.copyfile(source, snapshot)
        _check_source(source, identity)
        with zipfile.ZipFile(snapshot) as archive:
            members = _manifest(archive)
            if [(e.filename, e.file_size) for e, _ in members] != entries:
                raise PathDenied("ZIP contents changed.")
            policy = AccessPolicy.load()
            for entry, parts in members:
                final = target.joinpath(*parts)
                for i in range(1, len(parts) + 1):
                    policy.check(target.joinpath(*parts[:i]), write=True)
                output = stage.joinpath(*parts)
                if entry.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                output.parent.mkdir(parents=True, exist_ok=True)
                count = 0
                with archive.open(entry) as reader, output.open("xb") as writer:
                    while chunk := reader.read(65536):
                        count += len(chunk)
                        if count > entry.file_size:
                            raise PathDenied("ZIP expanded beyond declared size.")
                        writer.write(chunk)
                if count != entry.file_size:
                    raise PathDenied("ZIP member size mismatch.")
            _check_source(source, identity)
            _target(target)
            policy = AccessPolicy.load()
            for _, parts in members:
                for i in range(1, len(parts) + 1):
                    policy.check(target.joinpath(*parts[:i]), write=True)
        folders.check()
        _publish_directory(safe_path(stage), target)
    return str(target)


def _collect(sources):
    policy = AccessPolicy.load()
    records = []
    names = set()
    directories = []
    visited = 0
    total = 0

    def visit(path, name):
        nonlocal visited, total
        visited += 1
        if visited > MAX_FILES:
            raise PathDenied("Too many ZIP entries.")
        path = policy.check(path)
        _parts(name)
        key = name.casefold()
        if key in names:
            raise PathDenied("Archive names must be unique.")
        names.add(key)
        if path.is_dir():
            directories.append((path, name))
            for child in sorted(path.iterdir(), key=lambda p: p.name.casefold()):
                visit(child, name + "/" + child.name)
        else:
            identity = _selection_identity(path)
            total += identity[2]
            if total > MAX_BYTES:
                raise PathDenied("ZIP input exceeds 128 MiB.")
            records.append((path, name, identity))

    for source in sources:
        path = policy.check(source)
        visit(path, path.name)
    if not records and not directories:
        raise PathDenied("Select files or folders to archive.")
    return tuple(records), tuple(directories)


def create_zip(sources, destination, *, request_user=None, verify_inputs=None):
    sources = tuple(sources)
    if not sources:
        raise PathDenied("Select at least one source.")
    target = _target(destination)
    if target.suffix.lower() != ".zip":
        raise PathDenied("Choose a .zip output filename.")
    records, directories = _collect(sources)
    if verify_inputs:
        verify_inputs()
    if any(target == p or p in target.parents for p, _ in directories):
        raise PathDenied("Save outside the selected folder.")
    folders = DirectoryGuard.capture(target.parent, *(p.parent for p, _, _ in records),
                                     *(p for p, _ in directories))
    if not confirm("create_zip", {"sources": [str(p) for p in sources],
                                  "destination": str(target), "files": len(records),
                                  "bytes": sum(i[2] for _, _, i in records)},
                   RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return None
    folders.check()
    if _collect(sources) != (records, directories):
        raise PathDenied("Archive inputs changed.")
    _target(target)
    with tempfile.TemporaryDirectory(prefix=".veyl-zip-", dir=target.parent) as tmp:
        stage = Path(tmp) / "output.zip"
        with zipfile.ZipFile(stage, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for _, name in directories:
                archive.writestr(name + "/", b"")
            for path, name, identity in records:
                _check_source(path, identity)
                archive.write(path, name)
                _check_source(path, identity)
        with zipfile.ZipFile(stage) as archive:
            _manifest(archive)
            if archive.testzip() is not None:
                raise PathDenied("ZIP verification failed.")
        if _collect(sources) != (records, directories):
            raise PathDenied("Archive inputs changed.")
        _target(target)
        folders.check()
        _publish_new(safe_path(stage), target)
    return str(target)
