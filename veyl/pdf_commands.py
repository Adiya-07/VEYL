"""Recognize explicit PDF commands without involving the model."""
import re
from .resolver import resolve_unique, clarify, AmbiguousFile
from .session import _selection_identity
from pathlib import Path
from .language import _TOKEN, _ABSOLUTE, _unquote
from .nlu import is_negated, parse_pdf_intent, strict_json, request_body, is_request_question
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied
from .routing_types import NEEDS_UNDERSTANDING

_PREFIX = r"(?:(?:yo|hey|bro|please)[, ]+)*"
_SRC = r"(?P<source>" + _TOKEN + r")"
_SAVE = r"(?: save as (?P<destination>" + _TOKEN + r"))?"
_NUM = r"[0-9]{1,7}"
_PATTERNS = [
    (re.compile(_PREFIX + r"find (?P<source>" + _TOKEN + r")", re.I), "find_exact"),
    (re.compile(r"(?:add|insert) (?P<pages>a|" + _NUM + r") blank pages?(?: (?:to|in) (?!the beginning|the end)" + _SRC + r")?(?: (?:to the |at the )?(?P<place>beginning|end)| after page (?P<after>" + _NUM + r"))?", re.I), "pdf_insert"),
    (re.compile(r"rotate page (?P<page>" + _NUM + r") by (?P<angle>" + _NUM + r") degrees?", re.I), "pdf_rotate"),
    (re.compile(r"how many pages", re.I), "pdf_page_count"),
    (re.compile(_PREFIX + r"how many pages (?:are in|in|does) " + _SRC + r"(?: have)?", re.I), "pdf_page_count"),
    (re.compile(_PREFIX + r"rotate page (?P<page>" + _NUM + r") (?:of|in) " + _SRC + r" by (?P<angle>" + _NUM + r") degrees?" + _SAVE, re.I), "pdf_rotate"),
    (re.compile(_PREFIX + r"(?:remove|delete) page (?P<page>" + _NUM + r") from " + _SRC + _SAVE, re.I), "pdf_remove"),
    (re.compile(_PREFIX + r"extract pages (?P<start>" + _NUM + r") (?:to|through) (?P<end>" + _NUM + r") from " + _SRC + _SAVE, re.I), "pdf_extract"),
]


def _path(token, policy, workspace, write=False):
    value = _unquote(token)
    if _ABSOLUTE.match(value):
        return policy.check(value, write=write)
    if (not value or value in {".", ".."} or value.endswith((" ", "."))
            or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in value)):
        raise PathDenied("Use a workspace filename or quoted absolute path.")
    return policy.check(Path(workspace) / value, write=write)


def run_pdf_command(text, execute, context=None, policy=None, workspace=None, classify=None, choose_save=None, request_user=None, defer_unmatched=False):
    text = text.strip()
    if context is not None and context.file_choice is not None:
        reply = context.handle_file_choice(text)
        if reply is not None:
            return reply
    if is_negated(text):
        return None
    workspace = DEFAULT_WORKSPACE if workspace is None else workspace
    policy = AccessPolicy.load() if policy is None else policy
    original = text
    normalized = request_body(text)
    normalized = re.sub(r"^tell me (?=how many pages\b|what is the page count\b)", "", normalized, flags=re.I)
    # An interrogative mutation must be phrased as a direct request, not
    # a bare question. Read-only page count questions are still accepted.
    if not original.endswith("?") or is_request_question(original) or re.match(r"how many pages\b|what is the page count\b", normalized, re.I):
        text = normalized
    from .pdf_advanced import run_advanced_pdf

    def advanced_destination(token, source, suffix):
        return (_path(token, policy, workspace, write=True) if token else
                policy.check(source.with_name(f"{source.stem}_{suffix}.pdf"), write=True))

    try:
        advanced = run_advanced_pdf(text, context, policy, workspace, advanced_destination, request_user)
    except AmbiguousFile as exc:
        return clarify(exc, context, lambda: run_pdf_command(original, execute, context, policy, workspace, classify, choose_save, request_user), policy)
    if advanced is not None:
        return advanced
    creation = re.fullmatch(r"create (?:a (?:blank )?pdf (?:called|named) )?(?P<target>" + _TOKEN + r")(?: with (?P<pages>" + _NUM + r") blank pages?)?", text, re.I)
    if creation and (_unquote(creation["target"]).lower().endswith(".pdf") or re.match(r"create a (?:blank )?pdf (?:called|named) ", text, re.I)):
        try:
            target = _unquote(creation["target"])
            if not Path(target).suffix:
                target += ".pdf"
            if Path(target).suffix.lower() != ".pdf":
                raise PathDenied("PDF output must use the .pdf extension.")
            path = _path(target, policy, workspace, write=True)
            result = execute("pdf_create", {"path": str(path), "pages": int(creation["pages"] or 1)})
            return result.get("error") or f"Saved: {result['result']}"
        except (ValueError, OSError) as exc:
            return f"PDF request refused: {exc}"
    for regex, name in _PATTERNS:
        candidate = text.removesuffix("?").rstrip() if name == "pdf_page_count" else text
        match = regex.fullmatch(candidate)
        if not match:
            continue
        try:
            policy = AccessPolicy.load() if policy is None else policy
            workspace = DEFAULT_WORKSPACE if workspace is None else workspace
            parts = match.groupdict()
            token = parts.get("source") or "it"
            if name == "find_exact" and ("*" in token or "?" in token):
                continue
            if token.lower() == "it":
                if context is None:
                    raise PathDenied("Specify a PDF filename.")
                source = context.resolve()
            else:
                source = resolve_unique(_unquote(token), policy, workspace)
            if name == "find_exact":
                if context:
                    context.remember(source)
                return f"Found: {source}"
            if source.suffix.lower() != ".pdf":
                raise PathDenied("Specify a PDF file.")
            args = {"source": str(source)}
            if name != "pdf_page_count":
                suffix = {"pdf_rotate": "rotated", "pdf_remove": "removed",
                          "pdf_insert": "inserted", "pdf_extract": "extracted"}[name]
                replace = False
                if choose_save and not parts.get("destination"):
                    identity = _selection_identity(source)
                    choice = choose_save(source)
                    if choice is None:
                        return "PDF edit cancelled."
                    if choice not in {"copy", "replace"}:
                        raise PathDenied("Invalid save choice.")
                    if _selection_identity(AccessPolicy.load().check(source)) != identity:
                        raise PathDenied("Selected PDF changed during save choice.")
                    replace = choice == "replace"
                dest = (source if replace else _path(parts["destination"], policy, workspace, write=True)
                        if replace or parts.get("destination") else
                        policy.check(source.with_name(f"{source.stem}_{suffix}.pdf"), write=True))
                args["destination"] = str(dest)
                if name == "pdf_insert":
                    args["pages"] = 1 if parts["pages"].lower() == "a" else int(parts["pages"])
                    args["position"] = int(parts["after"]) if parts["after"] else (0 if (parts["place"] or "").lower() == "beginning" else -1)
                for key in ("page", "angle", "start", "end"):
                    if key in parts:
                        args[key] = int(parts[key])
                if replace:
                    from .pdf_tools import replace_pdf_edit
                    result = replace_pdf_edit(name, args, request_user=request_user,
                                              expected_identity=identity)
                    if result.startswith("Replaced:") and context is not None:
                        context.clear()
                        try:
                            context.remember(source)
                            context.current_output = source, _selection_identity(source)
                        except (OSError, ValueError, RuntimeError):
                            context.clear()
                            context.current_output = None
                            result += "\nReplacement saved, but file context could not be verified."
                    return result
            result = execute(name, args)
            if "error" in result:
                return str(result["error"])
            if name == "pdf_page_count":
                return f"{result['result']} page(s)."
            return f"Saved: {result['result']} (original preserved)."
        except AmbiguousFile as exc:
            return clarify(exc, context, lambda: run_pdf_command(original, execute, context, policy, workspace, classify, choose_save, request_user), policy)
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"PDF request refused: {exc}"
    if re.search(r"\b(?:pages?|sideways)\b(?!\.)|\bhow long\b.*\bpdf\b", text, re.I):
        command = None
        try:
            expected = parse_pdf_intent(original)
            if expected is None:
                if classify:
                    return "Please clarify the PDF operation, target and page numbers."
            else:
                data = strict_json(classify(original)) if classify else expected
                # A direct caller may request a second model check. The local
                # grammar already grounds the exact operation and parameters.
                if (not isinstance(data, dict) or data != expected
                        or any(type(data[key]) is not int for key in ("page", "angle", "start", "end") if key in data)):
                    raise ValueError("Model PDF intent does not match the request.")
                patterns = {"pdf_rotate": "rotate page {page} of {target} by {angle} degrees",
                            "pdf_remove": "remove page {page} from {target}",
                            "pdf_extract": "extract pages {start} to {end} from {target}",
                            "pdf_page_count": "how many pages are in {target}"}
                data = dict(data)
                target = data["target"]
                data["target"] = "it" if target == "it" else '"' + target + '"'
                command = patterns[data["intent"]].format(**data)
        except Exception:
            return "Please clarify the PDF operation, target and page numbers."
        # Keep execution outside the classification exception handler. An
        # execution failure is never a reason to reinterpret the request.
        if command is not None and command != text:
            return run_pdf_command(command, execute, context, policy, workspace,
                                   choose_save=choose_save, request_user=request_user)
    # Refuse unsupported page edits instead of letting the filesystem model
    # misinterpret them as deletion of an entire file.
    if (re.search(r"\b(?:rotate|remove|delete|extract|rearrange|split|merge|compress|edit|insert|add)\b", text, re.I)
            and re.search(r"\bpages?\b(?!\.)", text, re.I)
            or re.search(r"\b(?:rotate|extract|rearrange|split|merge|compress|edit)\b", text, re.I)
            and re.search(r"\.pdf\b|\bpdfs?\b", text, re.I)):
        return NEEDS_UNDERSTANDING if defer_unmatched else "Unsupported PDF request. Use explicit page count, rotate, remove or extract commands."
    return None
