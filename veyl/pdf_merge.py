"""Shared PDF selection and merge workflow."""
import os
import shutil
import tempfile
from pathlib import Path

from .path_policy import AccessPolicy, PathDenied, safe_path
from .pdf_assembly import recheck_selection, selection_state, stage_merge
from .pdf_tools import _check_size, _reader
from .publication import _publish_new
from .editing import preserve_original
from .session import _selection_identity


def inspect_input(value):
    path = AccessPolicy.load().check(value)
    if path.suffix.lower() != ".pdf":
        raise PathDenied("Choose a PDF file.")
    identity = _selection_identity(path)
    _check_size(path)
    with path.open("rb") as stream:
        reader = _reader(stream)
        if any(key in reader.trailer["/Root"] for key in ("/AcroForm", "/Perms")):
            raise PathDenied("Forms and certified PDFs cannot be merged yet.")
        count = len(reader.pages)
    if _selection_identity(path) != identity:
        raise PathDenied("File changed. Add it again.")
    return path, identity, count


def merge_copy(items, output, confirm, *, replace=False):
    if len(items) < 2 or Path(output).suffix.lower() != ".pdf":
        raise PathDenied("Choose at least two PDFs and a new PDF filename.")
    state = selection_state([item[0] for item in items], [output], replace=replace)
    inputs, (target,), _ = state
    if inputs != tuple((path, identity) for path, identity, _ in items):
        raise PathDenied("A selected file changed. Remove it and add it again.")
    if not confirm(inputs, target):
        return None
    recheck_selection(state, replace=replace)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".veyl-merge-") as folder:
        snapshots = []
        for i, (path, identity) in enumerate(inputs):
            if _selection_identity(AccessPolicy.load().check(path)) != identity:
                raise PathDenied("An input changed before copying.")
            snapshot = Path(folder) / f"{i}.pdf"
            shutil.copyfile(path, snapshot)
            snapshots.append(snapshot)
        recheck_selection(state, replace=replace)
        staged = Path(folder) / "merged.pdf"
        stage_merge(snapshots, staged)
        recheck_selection(state, replace=replace)
        if replace:
            preserve_original(target, dict(inputs)[target])
            recheck_selection(state, replace=True)
            os.replace(safe_path(staged), target)
        else:
            _publish_new(safe_path(staged), target)
    return target


