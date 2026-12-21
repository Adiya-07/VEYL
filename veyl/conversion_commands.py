"""Explicit and model-assisted conversion requests, grounded in user text."""
import re
from pathlib import Path

from .conversion import convert_file, format_name
from .language import _TOKEN, _unquote
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .resolver import resolve_unique, AmbiguousFile, clarify
from .nlu import is_negated, request_body, strict_json
from .routing_types import NEEDS_UNDERSTANDING

PREFIX = r"(?:(?:yo|hey|bro|bruh|please|pls|plz)[, ]+)*(?:(?:can|could|would) you |(?:i need|i want) you to |lemme )?"
REF = r"(?:it|that (?:file|image|photo|document|spreadsheet|video|audio|song|clip)|this (?:file|image|photo|document|spreadsheet|video|audio|song|clip))"
SRC = rf"(?:{REF}|{_TOKEN})"
TAIL = r"(?: please| pls| plz| real quick| right now| for me)?[.!?]?"
PATTERN = re.compile(
    rf"{PREFIX}(?:convert|change|turn|make) (?P<source>{SRC}) (?:to|into|as) (?:an? )?\.?(?P<format>[a-zA-Z0-9]+)(?: file| image| document| spreadsheet| video| audio)?(?: save as (?P<output>{_TOKEN}))?{TAIL}",
    re.I,
)
_FORMAT = re.compile(r"(?<![\w./\\-])(?:png|jpe?g|webp|bmp|tiff?|pdf|docx|xlsx|csv|txt|mp4|mkv|avi|webm|mov|mp3|wav|flac|m4a)(?![\w./\\-])", re.I)
_CUE = re.compile(r"\b(?:convert|change|turn|make|need|want|as|format)\b", re.I)
_UNSAFE = re.compile(r"\b(?:how|why|what|if|unless|when|whether|and|then|or|also|after|before|delete|remove|overwrite|replace|all|every|both|save|rename|move|crop|rotate|compress|resize|flip)\b", re.I)


def _model_fields(text, classify):
    formats = _FORMAT.findall(text)
    if (not classify or not _CUE.search(text) or _UNSAFE.search(text) or len(formats) != 1
            or not re.match(r"^(?:i (?:need|want)|convert|change|turn|make)\b", request_body(text), re.I)):
        return None
    data = strict_json(classify(text))
    if (not isinstance(data, dict) or set(data) != {"intent", "source", "format"}
            or any(type(v) is not str or len(v) > 1024 for v in data.values())
            or data["intent"] != "convert"):
        raise PathDenied("Please clarify one conversion.")
    source = data["source"]
    if format_name(data["format"]) != format_name(formats[0]):
        raise PathDenied("Specify the requested format explicitly.")
    tokens = [_unquote(m.group()) for m in re.finditer(_TOKEN, text.rstrip(".!?"))]
    filenames = [t for t in tokens if Path(t).suffix.lower() in
                 {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".pdf", ".docx", ".xlsx", ".csv", ".txt", ".mp4", ".mkv", ".avi", ".webm", ".mov", ".mp3", ".wav", ".flac", ".m4a"}]
    if re.fullmatch(REF, source, re.I):
        if filenames or not re.search(r"\b" + re.escape(source) + r"\b", text, re.I):
            raise PathDenied("Specify the actual file.")
    elif len(filenames) != 1 or source != filenames[0]:
        raise PathDenied("Specify one exact filename.")
    return {"source": source, "format": formats[0], "output": None}


def resolve_source(token, context, policy, workspace):
    if re.fullmatch(REF, token, re.I):
        if context is None:
            raise PathDenied("Specify a filename.")
        return context.resolve()
    return resolve_unique(token, policy, workspace)


def resolve_output(token, default, workspace):
    if not token:
        return default
    target = Path(_unquote(token))
    return target if target.is_absolute() else Path(workspace) / target


def run_conversion_command(text, context=None, *, policy=None, workspace=None, request_user=None, classify=None, defer_unmatched=False):
    text = text.strip()
    if is_negated(text):
        return None
    try:
        match = PATTERN.fullmatch(text)
        if match:
            fields = match.groupdict()
            source = _unquote(fields["source"])
        else:
            fields = _model_fields(text, classify)
            if fields is None:
                if re.match(PREFIX + r"convert\b", text, re.I):
                    return NEEDS_UNDERSTANDING if defer_unmatched else "Specify one exact filename and target format, e.g. convert photo.png to jpg."
                return None
            source = fields["source"]
        policy = AccessPolicy.load() if policy is None else policy
        workspace = DEFAULT_WORKSPACE if workspace is None else Path(workspace)
        source = resolve_source(source, context, policy, workspace)
        suffix = fields["format"].lower()
        target = resolve_output(fields["output"], source.with_suffix("." + suffix), workspace)
        if format_name(target.suffix) != format_name(suffix):
            raise PathDenied("Output extension must match the requested format.")
        result = convert_file(source, target, request_user=request_user)
        if not result:
            return "Conversion cancelled."
        if context is not None:
            context.remember(result, output=True)
        return f"Saved: {result}"
    except AmbiguousFile as exc:
        return clarify(exc, context, lambda: run_conversion_command(text, context, policy=policy, workspace=workspace, request_user=request_user, classify=classify), policy)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError) as exc:
        return f"Conversion refused: {exc}"
