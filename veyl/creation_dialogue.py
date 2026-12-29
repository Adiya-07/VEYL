"""Collect a blank document's name and type before the usual executor approval."""
from dataclasses import dataclass
from pathlib import Path
import re
from time import monotonic

from .nlu import request_body, valid_component, is_negated, outside_quotes

KINDS = {"word": ".docx", "word document": ".docx", "word file": ".docx",
         "excel": ".xlsx", "excel spreadsheet": ".xlsx", "spreadsheet": ".xlsx",
         "text": ".txt", "text file": ".txt", "plain text": ".txt",
         "pdf": ".pdf", "pdf file": ".pdf", "zip": ".zip", "zip archive": ".zip"}
KINDS.update({ext[1:]: ext for ext in tuple(KINDS.values())})
TYPES = "|".join(sorted(KINDS, key=len, reverse=True))
START = re.compile(
    rf"(?:i (?:need|want|would like|could use)|get me|give me|start|set up|"
    rf"let['’]s (?:start|make|create)|(?:create|make)(?: me)?) "
    rf"(?:an? )?(?:(?:new|blank|empty|fresh) )*(?P<kind>{TYPES}|file|document)"
    rf"(?:(?: called| named| titled) (?P<name>.+)| for (?:my |the )?[\w -]+)?", re.I)
RESERVED = re.compile(r"\b(?:and|or|then|also|in|inside|under|at|with|containing|include|"
                      r"overwrite|replace|delete|move|copy|rename|open|write|save|create|"
                      r"make|all|everything|anything|instead|if|unless|without|permissions?)\b", re.I)


def type_reply(text):
    body = " ".join(text.casefold().split()).rstrip(".!?")
    body = re.sub(r"^(?:actually[, ]+)?(?:make it |go with |let['’]s go with |i(?:'d| would) like )?(?:an? )?", "", body)
    return re.sub(r"(?:,? please| would be nice| is fine| works| instead)$", "", body)


def clean_name(value):
    quoted = len(value) > 2 and value[0] == value[-1] == '"'
    if quoted:
        value = value[1:-1]
    elif RESERVED.search(value) or not re.fullmatch(r"[\w][\w .-]{0,150}", value):
        return None
    if not valid_component(value) or value.casefold() in {
            "yes", "y", "ok", "okay", "no", "accept plan", "it", "this", "that",
            "file", "folder", "document", "them", "sure", "confirm", "cancel"}:
        return None
    return value


@dataclass
class DocumentDraft:
    name: str | None
    extension: str | None
    expires: float

    def prompt(self):
        if self.extension is None:
            return "What type of file would you like? Word, Excel, PDF, text or ZIP?"
        return f"What should I call the blank {self.extension} file?"

    def advance(self, context):
        if self.name is None or self.extension is None:
            context.language_dialogue = self
            return self.prompt()
        from .language import _resolve, DEFAULT_WORKSPACE
        from .path_policy import AccessPolicy
        suffix = Path(self.name).suffix
        if suffix and suffix.casefold() != self.extension:
            self.name = None
            context.language_dialogue = self
            return f"That extension conflicts with {self.extension}. What name should I use?"
        target = _resolve(self.name if suffix else self.name + self.extension,
                          AccessPolicy.load(), True, DEFAULT_WORKSPACE)
        result = context.execute("create_file", {"path": str(target)})
        return str(result.get("error", result.get("result")))

    def reply(self, text, context):
        context.language_dialogue = None
        if monotonic() > self.expires:
            return "The file request expired. No file created."
        if is_negated(text) or text.lower().strip(" .!?") in {"no", "never mind", "nevermind"}:
            return "File creation cancelled."
        body = request_body(text)
        both = re.fullmatch(rf"(?:actually[, ]+)?(?:make it |go with )?(?:an? )?({TYPES})(?:,? (?:and )?(?:called|named|call it|name it)) (.+)", body, re.I)
        if both:
            name = clean_name(both[2])
            if name is None:
                context.language_dialogue = self
                return self.prompt()
            self.extension, self.name = KINDS[both[1].lower()], name
            return self.advance(context)
        kind = KINDS.get(type_reply(text))
        if kind:
            self.extension = kind
        else:
            body = request_body(text)
            match = re.fullmatch(r"(?:call it|name it|something like|use the name|actually[, ]+call it) (.+)", body, re.I)
            if not match and re.match(r"^(?:find|show|list|help|convert|search|undo|clear|allow|grant|block|open|close|delete|move|rename|copy|make|create|i need|i want|what|where|why|how|can|could|please|read|run|take|change|actually|memory|performance|screen|zip|restore)\b", body, re.I):
                return None
            name = clean_name(match[1] if match else body)
            if not name or (not match and ("?" in text or self.extension is None)):
                context.language_dialogue = self
                return self.prompt()
            self.name = name
        return self.advance(context)


def start_document(text, context):
    body = request_body(text)
    if is_negated(text) or RESERVED.search(re.sub(r"^(?:let['’]s )?(?:create|make) ", "", outside_quotes(body), flags=re.I)):
        return None
    # A purpose is not necessarily the intended name. Ask for both details.
    if re.fullmatch(r"(?:(?:make|create|get|give) me|i (?:need|want|could use|would like)|i['’]d like) an? (?:[\w-]+ ){1,6}(?:file|document)", body, re.I) and not START.fullmatch(body):
        context.clear()
        return DocumentDraft(None, None, monotonic() + 180).advance(context)
    match = START.fullmatch(body)
    if not match:
        return None
    name = clean_name(match["name"]) if match["name"] else None
    if match["name"] and not name:
        return None
    if name and re.match(r"^(?:create|make) (?!me )", body, re.I):
        return None  # Keep established direct commands and type choices.
    ext = KINDS.get(match["kind"].casefold())
    if name and not ext:
        suffix = Path(name).suffix.casefold()
        if suffix and suffix not in KINDS.values():
            return None
        ext = suffix or None
    context.clear()
    return DocumentDraft(name, ext, monotonic() + 180).advance(context)
