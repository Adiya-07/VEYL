"""
tools.py — The fixed, whitelisted set of actions VEYL can take.

CRITICAL DESIGN RULE: the AI never generates or runs raw shell commands.
It can only ever request a call to one of these pre-written, tested
functions, with typed arguments. This file is the entire "surface area"
of what VEYL is capable of doing to the filesystem — keep it small and
review every addition carefully.
"""

import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime

from .permissions import RiskTier
from .registry import build_registry
from .pdf_tools import PDF_TOOLS
from .publication import _publish_new
from .path_policy import (AccessPolicy, PathDenied, prepare_paths, safe_path,
                          file_identity, stat_identity, directory_witness)
from .recovery import recoverable_delete
from .blank_files import PACKAGE_FORMATS, create_blank_package


# ---------------------------------------------------------------------------
# Each tool is registered with: the function, its risk tier, and a JSON-schema
# description used for Claude's tool-use / function-calling API.
# ---------------------------------------------------------------------------

MAX_SCAN_ENTRIES = 20_000
MAX_SCAN_RESULTS = 2_000


def _check_scan_limit(count, limit, kind):
    if count > limit:
        raise PathDenied(f"File {kind} limit reached ({limit:,}). No partial results returned. "
                         "Choose a narrower folder or a more specific search.")


def search_files(directory: str, pattern: str, recursive: bool = True) -> list[str]:
    """Search for files matching a glob pattern (e.g. '*.pdf') under a directory."""
    policy = AccessPolicy.load()
    base = policy.check(directory)
    matches = []
    import fnmatch
    pending = [base]
    scanned = 0
    while pending:
        current = pending.pop()
        if not policy.visible(current):
            continue
        for child in current.iterdir():
            scanned += 1
            _check_scan_limit(scanned, MAX_SCAN_ENTRIES, "scan")
            if not policy.visible(child):
                continue
            if child.is_dir() and recursive:
                pending.append(child)
            elif child.is_file() and fnmatch.fnmatchcase(child.name.casefold(), pattern.casefold()):
                matches.append(str(child))
                _check_scan_limit(len(matches), MAX_SCAN_RESULTS, "result")
    return matches


def list_directory(directory: str) -> list[str]:
    """List the contents of a directory (non-recursive)."""
    policy = AccessPolicy.load()
    base = policy.check(directory)
    results = []
    for scanned, child in enumerate(base.iterdir(), 1):
        _check_scan_limit(scanned, MAX_SCAN_ENTRIES, "scan")
        if policy.visible(child):
            results.append(str(child))
            _check_scan_limit(len(results), MAX_SCAN_RESULTS, "result")
    return results


def create_folder(path: str) -> str:
    """Create a folder (and any missing parent folders)."""
    args = prepare_paths("create_folder", {"path": path}, AccessPolicy.load())
    p = Path(args["path"])
    p.mkdir(parents=True, exist_ok=True)
    return str(p)


def create_file(path: str) -> str:
    """Create an empty text/extensionless file or a valid blank supported document."""
    p = Path(prepare_paths("create_file", {"path": path}, AccessPolicy.load())["path"])
    if p.suffix.lower() == ".pdf":
        return PDF_TOOLS["pdf_create"]["fn"](str(p))
    if p.suffix.lower() in PACKAGE_FORMATS:
        return create_blank_package(p)
    with p.open("xb"):
        pass
    return str(p)


def _move_new(source, destination):
    source, destination = safe_path(source), safe_path(destination)
    if source.stat().st_dev != destination.parent.stat().st_dev:
        raise PathDenied("Cross-volume move is not supported safely; original left unchanged.")
    _publish_new(source, destination)


def move_file(source: str, destination_folder: str) -> str:
    """Move one file without overwriting; same-volume only."""
    args = prepare_paths("move_file", {"source": source, "destination_folder": destination_folder}, AccessPolicy.load())
    src = Path(args["source"])
    dest_dir = Path(args["destination_folder"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = AccessPolicy.load().check(dest_dir / src.name, write=True)
    _move_new(src, dest)
    return str(dest)


def copy_file(source: str, destination_folder: str) -> str:
    """Stage a complete copy and publish it without overwriting."""
    args = prepare_paths("copy_file", {"source": source, "destination_folder": destination_folder}, AccessPolicy.load())
    src = Path(args["source"])
    dest_dir = Path(args["destination_folder"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = AccessPolicy.load().check(dest_dir / src.name, write=True)
    source_identity = file_identity(src)
    directories = directory_witness(src.parent, dest_dir)
    destination_dirs = directory_witness(dest_dir)
    staging = None
    staging_identity = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest_dir, delete=False) as stream:
            staging = Path(stream.name)
            info = os.fstat(stream.fileno())
            staging_identity = (info.st_dev, info.st_ino)
            with src.open("rb") as original:
                before = os.fstat(original.fileno())
                if stat_identity(before) != source_identity:
                    raise PathDenied("Source changed before copying.")
                shutil.copyfileobj(original, stream)
                after = os.fstat(original.fileno())
                if (stat_identity(after) != source_identity
                        or before.st_ctime_ns != after.st_ctime_ns):
                    raise PathDenied("Source changed during copying.")
            stream.flush()
            os.fsync(stream.fileno())
        def recheck():
            policy = AccessPolicy.load()
            prepare_paths("copy_file", args, policy)
            staged_info = safe_path(staging).stat()
            if (staged_info.st_dev, staged_info.st_ino) != staging_identity:
                raise PathDenied("Staged copy was replaced.")
            if (file_identity(src) != source_identity
                    or directory_witness(src.parent, dest_dir) != directories):
                raise PathDenied("Source or folder changed during copying.")
        recheck()
        shutil.copystat(src, staging)
        recheck()
        _publish_new(safe_path(staging), dest)
        return str(dest)
    finally:
        if staging is not None:
            # Do not unlink an unrelated file placed at the staging pathname.
            try:
                if directory_witness(dest_dir) == destination_dirs:
                    info = safe_path(staging).stat()
                    if (info.st_dev, info.st_ino) == staging_identity:
                        staging.unlink()
            except (OSError, PathDenied):
                pass


def rename_file(source: str, new_name: str) -> str:
    """Rename a file without overwriting another file."""
    from .validation import validate_arguments
    args = validate_arguments("rename_file", {"source": source, "new_name": new_name},
                              TOOL_REGISTRY["rename_file"]["input_schema"])
    args = prepare_paths("rename_file", args, AccessPolicy.load())
    src = Path(args["source"])
    dest = AccessPolicy.load().check(src.parent / args["new_name"], write=True)
    _move_new(src, dest)
    return str(dest)


def delete_file(path: str) -> str:
    """Move a single file to recovery after explicit confirmation."""
    return recoverable_delete(path)


# ---------------------------------------------------------------------------
# Tool registry: name -> (function, risk tier, description for the LLM)
# ---------------------------------------------------------------------------

FILESYSTEM_TOOLS = {
    "search_files": {
        "fn": search_files,
        "tier": RiskTier.READ_ONLY,
        "description": "Search for files matching a glob pattern under a directory.",
        "input_schema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory to search under"},
                "pattern": {"type": "string", "description": "Glob pattern, e.g. '*.pdf'"},
                "recursive": {"type": "boolean", "description": "Search subdirectories too", "default": True},
            },
            "required": ["directory", "pattern"],
        },
    },
    "list_directory": {
        "fn": list_directory,
        "tier": RiskTier.READ_ONLY,
        "description": "List the contents of a directory.",
        "input_schema": {
            "type": "object",
            "properties": {"directory": {"type": "string"}},
            "required": ["directory"],
        },
    },
    "create_folder": {
        "fn": create_folder,
        "tier": RiskTier.REVERSIBLE_WRITE,
        "description": "Create a new folder (including parent folders if needed).",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    "create_file": {
        "fn": create_file,
        "tier": RiskTier.REVERSIBLE_WRITE,
        "description": "Create a new empty file or valid blank PDF, DOCX, XLSX or ZIP, without overwriting.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    "move_file": {
        "fn": move_file,
        "tier": RiskTier.REVERSIBLE_WRITE,
        "description": "Move a file into a destination folder.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "destination_folder": {"type": "string"},
            },
            "required": ["source", "destination_folder"],
        },
    },
    "copy_file": {
        "fn": copy_file,
        "tier": RiskTier.REVERSIBLE_WRITE,
        "description": "Copy a file into a destination folder.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "destination_folder": {"type": "string"},
            },
            "required": ["source", "destination_folder"],
        },
    },
    "rename_file": {
        "fn": rename_file,
        "tier": RiskTier.REVERSIBLE_WRITE,
        "description": "Rename a file in place.",
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "new_name": {"type": "string", "description": "New filename only, e.g. meeting_notes.txt. Do not include a folder or path."},
            },
            "required": ["source", "new_name"],
        },
    },
    "delete_file": {
        "fn": delete_file,
        "tier": RiskTier.DESTRUCTIVE,
        "description": "Move a single file to recoverable storage. Requires explicit confirmation. Never permanently deletes it.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
}


TOOL_REGISTRY = build_registry(("filesystem", FILESYSTEM_TOOLS), ("pdf", PDF_TOOLS))


def claude_tool_schemas() -> list[dict]:
    """Build the tool-use schema list in Anthropic's format (kept for reference /
    in case you switch back to a paid API later)."""
    return [
        {
            "name": name,
            "description": entry["description"],
            "input_schema": entry["input_schema"],
        }
        for name, entry in TOOL_REGISTRY.items()
    ]


def ollama_tool_schemas() -> list[dict]:
    """Build the tool-use schema list in OpenAI/Ollama function-calling format."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": entry["description"],
                "parameters": entry["input_schema"],
            },
        }
        for name, entry in TOOL_REGISTRY.items()
    ]
