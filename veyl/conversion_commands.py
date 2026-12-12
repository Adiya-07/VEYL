"""Explicit single-file conversion syntax, shared by the CLI and GUI."""
import re
from pathlib import Path

from .conversion import convert_file, format_name
from .language import _TOKEN, _unquote
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .resolver import discover

_PATTERN = re.compile(
    rf"(?:(?:yo|hey|bro|please)[, ]+)*convert (?P<source>{_TOKEN}) to (?P<format>[a-zA-Z0-9]+)(?: save as (?P<output>{_TOKEN}))?",
    re.I,
)


def run_conversion_command(text, context=None, *, policy=None, workspace=None, request_user=None):
    match = _PATTERN.fullmatch(text.strip())
    if not match:
        if re.match(r"(?:(?:yo|hey|bro|please)[, ]+)*convert\b", text.strip(), re.I):
            return "Specify one exact filename and target format, e.g. convert photo.png to jpg."
        return None
    try:
        policy = AccessPolicy.load() if policy is None else policy
        workspace = DEFAULT_WORKSPACE if workspace is None else Path(workspace)
        source = _unquote(match["source"])
        if source.lower() == "it":
            if context is None:
                raise PathDenied("Specify a filename.")
            source = context.resolve()
        else:
            matches, _ = discover(source, policy, workspace)
            if len(matches) != 1:
                raise PathDenied("Expected one exact file match. Specify the path.")
            source = matches[0]
        suffix = match["format"].lower()
        if match["output"]:
            target = Path(_unquote(match["output"]))
            if not target.is_absolute():
                target = Path(workspace) / target
            if format_name(target.suffix) != format_name(suffix):
                raise PathDenied("Output extension must match the requested format.")
        else:
            target = source.with_suffix("." + suffix)
        result = convert_file(source, target, request_user=request_user)
        if not result:
            return "Conversion cancelled."
        if context is not None:
            context.remember(result)
        return f"Saved: {result}"
    except (OSError, ValueError, RuntimeError) as exc:
        return f"Conversion refused: {exc}"
