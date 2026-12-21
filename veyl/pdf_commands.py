"""Recognize explicit PDF commands without involving the model."""
import json
import re
from .resolver import discover
from .session import _selection_identity
from pathlib import Path
from .language import _TOKEN, _ABSOLUTE, _unquote
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied

_PREFIX = r"(?:(?:yo|hey|bro|please)[, ]+)*"
_SRC = r"(?P<source>" + _TOKEN + r")"
_SAVE = r"(?: save as (?P<destination>" + _TOKEN + r"))?"
_NUM = r"[0-9]{1,7}"
_PATTERNS = [
    (re.compile(r"find (?P<source>" + _TOKEN + r")", re.I), "find_exact"),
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


def run_pdf_command(text, execute, context=None, policy=None, workspace=None, classify=None, choose_save=None, request_user=None):
    text = text.strip()
    workspace = DEFAULT_WORKSPACE if workspace is None else workspace
    policy = AccessPolicy.load() if policy is None else policy
    selected = None
    if context and context.pending:
        pending, choices = context.pending
        context.pending = None
        if text.isdecimal() and len(text) < 8:
            index = int(text) - 1
            if not 0 <= index < len(choices):
                context.pending = pending, choices
                return "Choose a listed number."
            selected, identity = choices[index]
            try:
                if _selection_identity(policy.check(selected)) != identity:
                    return "The selected file changed. Search again."
            except (OSError, ValueError):
                return "The selected file is unavailable. Search again."
            text = pending
        elif text.lower() == "cancel":
            return "Selection cancelled."
    from .pdf_advanced import run_advanced_pdf

    def advanced_destination(token, source, suffix):
        return (_path(token, policy, workspace, write=True) if token else
                policy.check(source.with_name(f"{source.stem}_{suffix}.pdf"), write=True))

    advanced = run_advanced_pdf(text, context, policy, workspace, advanced_destination, request_user)
    if advanced is not None:
        return advanced
    creation = re.fullmatch(r"create (?:a (?:blank )?pdf (?:called|named) )?(?P<target>" + _TOKEN + r")(?: with (?P<pages>" + _NUM + r") blank pages?)?", text, re.I)
    if creation and _unquote(creation["target"]).lower().endswith(".pdf"):
        try:
            path = _path(creation["target"], policy, workspace, write=True)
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
            if name == "find_exact" and ("*" in token or "?" in token or "." not in token):
                continue
            if token.lower() == "it":
                if context is None:
                    raise PathDenied("Specify a PDF filename.")
                source = context.resolve()
            else:
                if selected is None:
                    matches, suggestions = discover(_unquote(token), policy, workspace)
                    if not matches:
                        return "No exact match. " + ("Similar files: " + ", ".join(map(str, suggestions)) if suggestions else "Specify another filename.")
                    if len(matches) > 1:
                        if context:
                            context.pending = text, [(p, _selection_identity(p)) for p in matches]
                        return "Which file?\n" + "\n".join(f"{i}. {p.relative_to(workspace)}" for i, p in enumerate(matches, 1))
                    source = matches[0]
                else:
                    source = selected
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
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            return f"PDF request refused: {exc}"
    if classify and re.search(r"\b(?:pages?|sideways)\b(?!\.)|\bhow long\b.*\bpdf\b", text, re.I):
        try:
            data = json.loads(classify(text))
            patterns = {"pdf_rotate": "rotate page {page} of {target} by {angle} degrees",
                        "pdf_remove": "remove page {page} from {target}",
                        "pdf_extract": "extract pages {start} to {end} from {target}",
                        "pdf_page_count": "how many pages are in {target}"}
            template = patterns[data["intent"]]
            required = {key for key in ("page", "angle", "start", "end") if "{" + key + "}" in template}
            if set(data) - {"intent", "target"} != required:
                raise ValueError("Unexpected PDF arguments.")
            target = data.get("target") or "it"
            if target == "it" and re.search(r"\S+\.pdf\b", text, re.I):
                raise ValueError("Specify the PDF named in the request.")
            if target != "it":
                # Match a complete filename token, including quoted paths with spaces.
                tokens = [_unquote(item.group()).casefold()
                          for item in re.finditer(_TOKEN, text.rstrip("?!"))]
                if target.casefold() not in tokens or '"' in target:
                    raise ValueError("Specify the exact PDF filename.")
            if data["intent"] == "pdf_rotate" and not re.search(r"clockwise|counterclockwise|degrees?|left|right", text, re.I):
                return "Which direction should I rotate the page?"
            for key in ("page", "angle", "start", "end"):
                if "{" + key + "}" in template and type(data.get(key)) is not int:
                    raise ValueError()
            data["target"] = "it" if target == "it" else '"' + target + '"'
            return run_pdf_command(template.format(**data), execute, context, policy, workspace, choose_save=choose_save, request_user=request_user)
        except Exception:
            return "Please clarify the PDF operation, target and page numbers."
    # Refuse unsupported page edits instead of letting the filesystem model
    # misinterpret them as deletion of an entire file.
    if (re.search(r"\b(?:rotate|remove|delete|extract|rearrange|split|merge|compress|edit|insert|add)\b", text, re.I)
            and re.search(r"\bpages?\b(?!\.)", text, re.I)
            or re.search(r"\b(?:rotate|extract|rearrange|split|merge|compress|edit)\b", text, re.I)
            and re.search(r"\.pdf\b|\bpdfs?\b", text, re.I)):
        return "Unsupported PDF request. Use explicit page count, rotate, remove or extract commands."
    return None
