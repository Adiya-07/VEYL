"""Explicit contextual image operations with common confirmation and copy export."""
import re
from pathlib import Path

from .images import _FORMATS, inspect_image, edit_image, resize_image, compress_image
from .conversion_commands import PREFIX, REF, SRC, TAIL, resolve_source, resolve_output
from .language import _TOKEN, _unquote
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied, DirectoryGuard
from .permissions import confirm, RiskTier
from .nlu import is_negated
from .resolver import AmbiguousFile, clarify
from .editing import _check_paths

_SOURCE = rf"(?P<source>{SRC})"
_SAVE = rf"(?: save as (?P<output>{_TOKEN}))?{TAIL}"
_N = r"[0-9]{1,5}"
_PATTERNS = (
    ("resize", rf"(?:resize|scale) {_SOURCE} to (?P<width>{_N})(?: pixels? wide| px wide| pixels?| px)?"),
    ("rotate", rf"(?:rotate|turn) {_SOURCE} (?:by )?(?P<angle>90|180|270)(?: degrees?)?(?: (?P<direction>clockwise|counterclockwise|anticlockwise))?"),
    ("rotate", rf"(?:rotate|turn) {_SOURCE} (?:to the )?(?P<direction>left|right)"),
    ("flip", rf"(?:flip|mirror) {_SOURCE} (?P<axis>horizontally|vertically|horizontal|vertical)"),
    ("crop", rf"crop {_SOURCE} (?:to )?(?P<box>{_N}(?:\s*,\s*{_N}){{3}})"),
    ("compress", rf"compress {_SOURCE}(?: (?:at|to|with) (?:quality )?(?P<quality>{_N})(?: percent|%)?)?"),
    ("compress", rf"make {_SOURCE} smaller(?:,? quality (?P<quality>{_N}))?"),
)


def run_image_command(text, context=None, *, policy=None, workspace=None, request_user=None):
    if is_negated(text):
        return None
    for operation, pattern in _PATTERNS:
        match = re.fullmatch(PREFIX + pattern + _SAVE, text.strip(), re.I)
        if not match:
            continue
        fields = match.groupdict()
        token = _unquote(fields["source"])
        try:
            if not re.fullmatch(REF, token, re.I) and Path(token).suffix and Path(token).suffix.lower() not in _FORMATS:
                return None
            if re.fullmatch(REF, token, re.I) and context is None:
                return None
            policy = AccessPolicy.load() if policy is None else policy
            workspace = DEFAULT_WORKSPACE if workspace is None else Path(workspace)
            source = resolve_source(token, context, policy, workspace)
            if source.suffix.lower() not in _FORMATS:
                return None
            item = inspect_image(source)
            suffix = ".jpg" if operation == "compress" and source.suffix.lower() not in {".jpg", ".jpeg", ".webp"} else source.suffix
            target = resolve_output(fields.get("output"), source.with_name(f"{source.stem}_{operation}{suffix}"), workspace)
            _, target = _check_paths(source, target)
            args = {"source": str(source), "destination": str(target), "operation": operation}
            if operation == "resize":
                value = int(fields["width"])
                args["width"] = value
            elif operation == "rotate":
                direction = (fields.get("direction") or "clockwise").lower()
                value = int(fields.get("angle") or 90)
                if direction in {"left", "counterclockwise", "anticlockwise"}:
                    value = 360 - value
                args["clockwise_degrees"] = value
            elif operation == "flip":
                value = fields["axis"].lower().removesuffix("ly")
                args["axis"] = value
            elif operation == "crop":
                value = tuple(int(n) for n in fields["box"].split(","))
                args["crop_box"] = value
            else:
                value = int(fields.get("quality") or 75)
                args.update(quality=value, warning="Lossy compression; original preserved.")
            folders = DirectoryGuard.for_files(source, target)
            if not confirm("image_" + operation, args, RiskTier.REVERSIBLE_WRITE, request_user=request_user):
                return "Image operation cancelled."
            folders.check()
            if operation == "resize":
                result = resize_image(item, target, value)
            elif operation == "rotate":
                result = edit_image(item, target, "rotate" + str(value))
            elif operation == "flip":
                result = edit_image(item, target, "flip_" + value)
            elif operation == "crop":
                result = edit_image(item, target, "crop", box=value)
            else:
                result = compress_image(item, target, value)
            if context is not None:
                context.remember(result, output=True)
            if operation == "compress":
                return f"Saved: {result} ({item[1][2]} to {Path(result).stat().st_size} bytes)"
            return f"Saved: {result}"
        except AmbiguousFile as exc:
            return clarify(exc, context, lambda: run_image_command(text, context, policy=policy, workspace=workspace, request_user=request_user), policy)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"Image request refused: {exc}"
    return None
