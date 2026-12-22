"""Context-aware media editing using the shared confirmation system."""
import re
from pathlib import Path

from .conversion_commands import PREFIX, SRC, REF, TAIL, resolve_source, resolve_output
from .language import _TOKEN, _unquote
from .media import FORMATS, VIDEO, transform_media
from .editing import _check_paths
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, DirectoryGuard
from .permissions import confirm, RiskTier
from .nlu import is_negated
from .resolver import AmbiguousFile, clarify
from .session import _selection_identity

_SOURCE = rf"(?P<source>{SRC})"
_SAVE = rf"(?: save as (?P<output>{_TOKEN}))?{TAIL}"
_TIME = r"(?:\d{1,4}(?:\.\d{1,3})?|\d{1,2}:\d{2}(?::\d{2})?)"
_PATTERNS = (
    ("trim", rf"(?:trim|cut) {_SOURCE} from (?P<start>{_TIME})(?: seconds?)? to (?P<end>{_TIME})(?: seconds?)?"),
    ("compress", rf"compress {_SOURCE}(?: (?:at|with|to) (?:quality |crf )(?P<quality>\d{{1,2}}))?"),
    ("compress", rf"make {_SOURCE} smaller"),
    ("audio", rf"(?:extract|get) (?:the )?audio from {_SOURCE}(?: (?:as|to) (?P<format>mp3|wav|flac|m4a))?"),
)


def _seconds(text):
    parts = text.split(":")
    if len(parts) == 1:
        return float(text)
    values = [int(p) for p in parts]
    if any(p >= 60 for p in values[1:]):
        raise PathDenied("Invalid time.")
    return sum(p * 60 ** (len(values) - i - 1) for i, p in enumerate(values))


def run_media_command(text, context=None, *, policy=None, workspace=None, request_user=None):
    if is_negated(text):
        return None
    for operation, pattern in _PATTERNS:
        match = re.fullmatch(PREFIX + pattern + _SAVE, text.strip(), re.I)
        if not match:
            continue
        fields = match.groupdict()
        token = _unquote(fields["source"])
        if not re.fullmatch(REF, token, re.I) and Path(token).suffix and Path(token).suffix.lower().lstrip(".") not in FORMATS:
            return None
        try:
            policy = AccessPolicy.load() if policy is None else policy
            workspace = DEFAULT_WORKSPACE if workspace is None else Path(workspace)
            source = resolve_source(token, context, policy, workspace)
            src = source.suffix.lower().lstrip(".")
            if src not in FORMATS:
                return None
            if operation == "compress" and src not in VIDEO:
                raise PathDenied("Video compression is supported; convert audio to MP3 or M4A instead.")
            dst = (fields.get("format") or "mp3").lower() if operation == "audio" else src
            target = resolve_output(fields.get("output"), source.with_name(f"{source.stem}_{operation}.{dst}"), workspace)
            if target.suffix.lower() != "." + dst:
                raise PathDenied("Output extension must match the selected format.")
            source, target = _check_paths(source, target)
            identity = _selection_identity(source)
            start = _seconds(fields["start"]) if operation == "trim" else None
            end = _seconds(fields["end"]) if operation == "trim" else None
            quality = int(fields.get("quality") or (32 if operation == "compress" else 23))
            folders = DirectoryGuard.for_files(source, target)
            if not confirm("media_" + operation, {"source": str(source), "destination": str(target),
                       "start_seconds": start, "end_seconds": end, "quality": quality,
                       "note": "Re-encoded primary streams; original preserved."},
                       RiskTier.REVERSIBLE_WRITE, request_user=request_user):
                return "Media operation cancelled."
            folders.check()
            result = transform_media(source, target, (src, dst), identity, start=start, end=end,
                                     quality=quality, smaller=operation == "compress")
            if context is not None:
                context.remember(result, output=True)
            return f"Saved: {result} ({identity[2]} to {Path(result).stat().st_size} bytes)"
        except AmbiguousFile as exc:
            return clarify(exc, context, lambda: run_media_command(text, context, policy=policy, workspace=workspace, request_user=request_user), policy)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"Media request refused: {exc}"
    return None
