"""Contextual ZIP commands for the terminal and desktop window."""
import re
import zipfile
from pathlib import Path

from .archives import create_zip, extract_zip, inspect_zip
from .conversion_commands import PREFIX, REF, TAIL, resolve_source, resolve_output
from .language import _TOKEN, _unquote
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .nlu import is_negated
from .resolver import AmbiguousFile, clarify

_GROUP = r"(?:those files|these files|selected files|the selected files)"
_ARCHIVE_REF = r"(?:that archive|this archive|that zip|this zip)"
_SOURCE = rf"(?P<source>{_GROUP}|{_ARCHIVE_REF}|{REF}|{_TOKEN})"
_PATTERNS = (
    ("create", rf"(?:zip|archive) {_SOURCE}(?: (?:into|as|to|save as) (?P<output>{_TOKEN}))?"),
    ("create", rf"compress {_SOURCE} (?:into|as|to) (?P<output>{_TOKEN})"),
    ("extract", rf"(?:unzip|extract) {_SOURCE}(?: (?:to|into) (?P<output>{_TOKEN}))?"),
    ("inspect", rf"(?:inspect|list contents of|show (?:me )?what(?:'s| is) inside) {_SOURCE}"),
)


def _sources(token, context, policy, workspace, operation):
    if re.fullmatch(_GROUP, token, re.I):
        if operation != "create" or context is None:
            raise PathDenied("Select a single ZIP or explicitly select files to archive.")
        return context.resolve_many()
    if re.fullmatch(_ARCHIVE_REF, token, re.I):
        token = "it"
    if operation == "create" and not re.fullmatch(REF, token, re.I):
        # Named folders may be selected directly in the approved workspace.
        candidate = policy.check(Path(workspace) / Path(token))
        if candidate.is_dir():
            return (candidate,)
    return (resolve_source(token, context, policy, workspace),)


def run_archive_command(text, context=None, *, policy=None, workspace=None, request_user=None):
    if is_negated(text):
        return None
    for operation, pattern in _PATTERNS:
        match = re.fullmatch(PREFIX + pattern + TAIL, text.strip(), re.I)
        if not match:
            continue
        fields = match.groupdict()
        token = _unquote(fields["source"])
        out = fields.get("output")
        if operation == "create" and out and Path(_unquote(out)).suffix.lower() != ".zip":
            if text.lower().lstrip().startswith("compress"):
                return None
            return "Choose a .zip output filename."
        if operation != "create" and not re.fullmatch(rf"{REF}|{_ARCHIVE_REF}", token, re.I) and Path(token).suffix and Path(token).suffix.lower() != ".zip":
            return None
        try:
            policy = AccessPolicy.load() if policy is None else policy
            workspace = DEFAULT_WORKSPACE if workspace is None else Path(workspace)
            if operation == "inspect" and not Path(token).suffix and not re.fullmatch(rf"{REF}|{_ARCHIVE_REF}", token, re.I) and policy.check(Path(workspace) / token).is_dir():
                return None
            sources = _sources(token, context, policy, workspace, operation)
            source = sources[0]
            if operation != "create" and source.suffix.lower() != ".zip":
                return None
            if operation == "inspect":
                entries = inspect_zip(source)
                return f"{len(entries)} ZIP entries:\n" + "\n".join(
                    f"{name!r} ({size} bytes)" for name, size in entries)
            if operation == "create":
                default = source.with_name(source.name + ".zip") if len(sources) == 1 else Path(workspace) / "selected.zip"
                target = resolve_output(out, default, workspace)
                result = create_zip(sources, target, request_user=request_user)
                if result and context is not None:
                    context.remember(result, output=True)
            else:
                target = resolve_output(out, source.with_name(source.stem + "_extracted"), workspace)
                result = extract_zip(source, target, request_user=request_user)
            return f"Saved: {result}" if result else "Archive operation cancelled."
        except AmbiguousFile as exc:
            return clarify(exc, context, lambda: run_archive_command(text, context, policy=policy, workspace=workspace, request_user=request_user), policy)
        except (OSError, ValueError, RuntimeError, TypeError, zipfile.BadZipFile) as exc:
            return f"Archive request refused: {exc}"
    return None
