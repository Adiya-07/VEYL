"""Internal single-input PDF and file editing transaction.

Only trusted Python tool implementations may supply transform/validate callbacks.
Callers must obtain user approval through the shared executor before invoking this
helper. It is not a registered tool, sandbox, or arbitrary code execution API.
"""
import os
import shutil
import tempfile
from uuid import uuid4
from pathlib import Path

from .path_policy import AccessPolicy, PathDenied, safe_path, DirectoryGuard
from .publication import _publish_new
from .undo import _fingerprint


def _check_paths(source, destination, *, replace=False):
    policy = AccessPolicy.load()
    source = policy.check(source)
    destination = policy.check(destination, write=True)
    policy.check(destination.parent, write=True)
    if not source.is_file():
        raise PathDenied("An existing regular input file is required.")
    if not destination.parent.is_dir():
        raise PathDenied("An existing approved output directory is required.")
    if replace:
        if source != destination:
            raise PathDenied("Replacement must target the selected original.")
    elif source == destination or destination.exists():
        raise PathDenied("Choose a new output filename; overwriting is forbidden.")
    return source, destination


def preserve_original(source, expected_identity):
    """Publish a verified sibling backup before an explicitly approved replacement."""
    from .session import _selection_identity

    policy = AccessPolicy.load()
    source = policy.check(source, write=True)
    policy.check(source.parent, write=True)
    if _selection_identity(source) != expected_identity:
        raise PathDenied("Original changed before backup.")
    before = _fingerprint(source)
    folders = DirectoryGuard.for_files(source)
    target = policy.check(source.with_name(
        f"veyl-backup-{uuid4().hex[:12]}-{source.name}"), write=True)
    if target.exists():
        raise PathDenied("Backup filename already exists.")
    with tempfile.TemporaryDirectory(prefix=".veyl-backup-", dir=source.parent) as tmp:
        staged = Path(tmp) / "original.pdf"
        with source.open("rb") as reader, staged.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        if _fingerprint(staged)["sha256"] != before["sha256"]:
            raise PathDenied("Backup verification failed.")
        policy = AccessPolicy.load()
        if (policy.check(source, write=True) != source
                or policy.check(target, write=True) != target
                or _fingerprint(source) != before):
            raise PathDenied("Original or permission changed before backup.")
        policy.check(source.parent, write=True)
        folders.check()
        _publish_new(staged, target)
    if _fingerprint(target)["sha256"] != before["sha256"]:
        raise PathDenied("Published backup failed verification.")
    return target


def transform_file(source, destination, transform, validate, *, replace_identity=None, source_identity=None):
    """Transform a staged snapshot; validate and publish the result.

    transform(snapshot, output) must create and close a new output file.
    validate(output) must return exactly True for a valid format/result.
    Neither callback is supplied by an LLM. Originals are never passed to
    the editing callback. A successful return is the canonical output path.
    """
    if not callable(transform) or not callable(validate):
        raise TypeError("Trusted transform and validation callbacks are required.")
    from .session import _selection_identity

    replace = replace_identity is not None
    source, destination = _check_paths(source, destination, replace=replace)
    expected_identity = replace_identity if replace else source_identity
    if expected_identity is not None and _selection_identity(source) != expected_identity:
        raise PathDenied("The selected original changed.")
    before = _fingerprint(source)
    folders = DirectoryGuard.for_files(source, destination)

    # Work beside the destination so final publication is on the same volume.
    # Temporary files are removed after ordinary success, failure or cancellation.
    with tempfile.TemporaryDirectory(prefix=".veyl-edit-", dir=destination.parent) as tmp:
        stage = safe_path(Path(tmp))
        snapshot = stage / ("input" + source.suffix)
        output = stage / ("output" + destination.suffix)
        if _check_paths(source, destination, replace=replace) != (source, destination):
            raise PathDenied("Input or output path changed.")
        with source.open("rb") as original, snapshot.open("xb") as working:
            shutil.copyfileobj(original, working)
        if _fingerprint(source) != before or _fingerprint(snapshot)["sha256"] != before["sha256"]:
            raise PathDenied("Input changed during staging.")

        folders.check()
        transform(snapshot, output)
        folders.check()
        # Reject links, directories and special files before format validation.
        output = safe_path(output)
        fingerprint = _fingerprint(output)
        if validate(output) is not True:
            raise PathDenied("Edited output failed validation.")
        folders.check()
        if _fingerprint(output) != fingerprint:
            raise PathDenied("Output changed during validation.")
        with output.open("r+b") as stream:
            stream.flush()
            os.fsync(stream.fileno())

        # Re-read policy and verify source again after the potentially slow edit.
        if _check_paths(source, destination, replace=replace) != (source, destination):
            raise PathDenied("Input or output path changed.")
        if _fingerprint(source) != before:
            raise PathDenied("Original changed during editing. Output not saved.")
        if _fingerprint(output) != fingerprint:
            raise PathDenied("Staged output changed before saving.")
        if expected_identity is not None and _selection_identity(source) != expected_identity:
            raise PathDenied("The selected original changed.")
        if replace:
            preserve_original(source, expected_identity)
            if (_check_paths(source, destination, replace=True) != (source, destination)
                    or _fingerprint(source) != before):
                raise PathDenied("Original changed after backup; replacement refused.")
            folders.check()
            os.replace(output, destination)
        else:
            folders.check()
            _publish_new(output, destination)
        return str(destination)
