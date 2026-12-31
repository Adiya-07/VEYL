"""Collect a blank document's name and type before the usual executor approval."""
from dataclasses import dataclass
from pathlib import Path
import re
from time import monotonic

from .understanding import _one_edit, _NEW_COMMAND, NAME_REPLY
from .nlu import request_body, valid_component, is_negated, outside_quotes

KINDS = {"word": ".docx", "word document": ".docx", "word file": ".docx",
         "excel": ".xlsx", "excel spreadsheet": ".xlsx", "spreadsheet": ".xlsx",
         "text": ".txt", "text file": ".txt", "plain text": ".txt",
         "pdf": ".pdf", "pdf file": ".pdf", "zip": ".zip", "zip archive": ".zip"}
KINDS.update({ext[1:]: ext for ext in tuple(KINDS.values())})
TYPES = "|".join(sorted(KINDS, key=len, reverse=True))
START = re.compile(
    rf"(?:i (?:need|want|would like|could use)|get me|give me|start|set up|put together|"
    rf"let['’]s (?:start|make|create)|(?:create|make)(?: me)?) "
    rf"(?:an? )?(?:(?:new|blank|empty|fresh) )*(?P<kind>{TYPES}|file|document)"
    rf"(?:(?: called| named| titled) (?P<name>.+)| for (?:my |the )?[\w -]+)?", re.I)
RESERVED = re.compile(r"\b(?:and|or|then|also|in|inside|under|at|with|containing|include|"
                      r"overwrite|replace|delete|move|copy|rename|open|write|save|create|"
                      r"make|all|everything|anything|instead|if|unless|without|permissions?)\b", re.I)


CHOICES = {**KINDS, "1": ".txt", "2": ".pdf", "3": "", "4": ".docx",
           "5": ".xlsx", "6": ".zip", "no extension": "", "without extension": "",
           "extensionless": "", "txt file": ".txt", "zip file": ".zip"}
CHOICES.update({ext: ext for ext in KINDS.values()})


def named_typo(body):
    """Allow one structural typo to start a question, never to create a file."""
    match = re.fullmatch(
        r"(create|make|i need|i want|[a-z]{5,7}) (?:an? )?(?:new |blank |empty )?"
        r"([a-z]{3,9}) (?:called|named|titled) (.+)", body, re.I)
    if not match:
        return None
    action, noun = match[1].casefold(), match[2].casefold()
    if action in {"create", "make", "i need", "i want"}:
        if not any(_one_edit(noun, word) for word in ("file", "document")):
            return None
    elif noun not in {"file", "document"} or not _one_edit(action, "create"):
        return None
    return clean_name(match[3])


# Match a whole answer around one known format. A second type, a condition,
# an extra operation or any unexplained text must prevent a format selection.
FORMAT_ANSWER = re.compile(
    r"(?:(?:actually|wait|sorry)[, ]+)*"
    r"(?:(?:make (?:it|that)|go with|let['’]s (?:go with|do)|i(?:'d| would) like|"
    r"(?:can|could) (?:it|that) be) )?"
    r"(?:just )?(?:an? )?(" + "|".join(map(re.escape, sorted(CHOICES, key=len, reverse=True))) + r")"
    r"(?: would be (?:nice|great|fine|perfect)| is (?:fine|great|perfect)| works(?: for me)?|"
    r" sounds (?:fine|good|great)| instead)?(?:,? please)?", re.I)


def type_reply(text):
    match = FORMAT_ANSWER.fullmatch(" ".join(text.casefold().split()).rstrip(".!?"))
    return match[1] if match else None


def clean_name(value):
    quoted = len(value) > 2 and value[0] == value[-1] == '"'
    if quoted:
        value = value[1:-1]
    elif RESERVED.search(value) or not re.fullmatch(r"[\w][\w .=-]{0,150}", value):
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
    folder: Path | None = None
    awaiting_name: bool = False

    def prompt(self):
        if self.awaiting_name:
            return "What name should I use?"
        if self.extension is None:
            return "What type of file would you like? Word, Excel, PDF, text or ZIP?"
        return f"What should I call the blank {self.extension or 'extensionless'} file?"

    def advance(self, context):
        from .language import _resolve, DEFAULT_WORKSPACE
        from .path_policy import AccessPolicy
        if self.name and self.extension is None:
            target = AccessPolicy.load().check((self.folder or DEFAULT_WORKSPACE) / self.name, write=True)
            context.creation_type = (target, self.expires)
            return context.creation_type_prompt(target)
        if self.name is None or self.extension is None:
            context.language_dialogue = self
            return self.prompt()
        suffix = Path(self.name).suffix
        if suffix and suffix.casefold() != self.extension:
            self.name = None
            context.language_dialogue = self
            return f"That extension conflicts with {self.extension}. What name should I use?"
        target = _resolve(self.name if suffix else self.name + self.extension,
                          AccessPolicy.load(), True, self.folder or DEFAULT_WORKSPACE)
        result = context.execute("create_file", {"path": str(target)})
        return str(result.get("error", result.get("result")))

    def reply(self, text, context):
        context.language_dialogue = None
        if monotonic() > self.expires:
            return "The file request expired. No file created."
        body = request_body(text)
        if not body:
            return None
        # A contrast must identify two complete formats. Other negations
        # still cancel, including instructions such as "do not create it".
        contrast = re.fullmatch(rf"not (?:an? )?({TYPES})(?:, | but )(?:an? )?({TYPES})", body, re.I)
        if contrast and KINDS[contrast[1].casefold()] != KINDS[contrast[2].casefold()] and "?" not in text:
            self.extension = KINDS[contrast[2].casefold()]
            return self.advance(context)
        if re.fullmatch(r"(?:what (?:are my options|(?:file )?(?:formats|types) (?:can i use|do you support))|"
                        r"(?:show|list) (?:the )?(?:options|formats))", body, re.I):
            return "Available formats include Word, Excel, PDF, text and ZIP. " + self.advance(context)
        if is_negated(text) or body.casefold().strip(" .!?") in {"no", "never mind", "nevermind"}:
            return "File creation cancelled. No file created."
        if re.match(r"^(?:maybe|perhaps|unless|if|either|i don['’]?t know|unsure)\b", body, re.I):
            return self.advance(context)
        both = re.fullmatch(
            rf"(?:(?:no|actually|wait|sorry)[, ]+)*(?:make it |go with )?(?:an? )?"
            rf"({TYPES})(?:,? (?:and )?(?:called|named|call it|name it)) (.+)", body, re.I)
        correction = NAME_REPLY.fullmatch(body)
        value = type_reply(body)
        if re.fullmatch(r"(?:(?:no|nah|actually|wait|sorry)[, ]+)*(?:call it|name it|rename it to|change its name to)[ :=–—-]*", body, re.I):
            self.name = None
            self.awaiting_name = True
            return self.advance(context)
        if both or correction:
            name = clean_name(both[2] if both else correction[1])
            if not name:
                self.name = None
                self.awaiting_name = True
                return "Please give me a valid filename. " + self.advance(context)
            self.name = name
            if both:
                self.extension = KINDS[both[1].casefold()]
            elif self.extension is None and Path(name).suffix.casefold() in KINDS.values():
                self.extension = Path(name).suffix.casefold()
        elif value in CHOICES and (self.name or not value.isdigit()):
            self.extension = CHOICES[value]
        elif START.fullmatch(body) or named_typo(body) or _NEW_COMMAND.match(body) or re.match(
                r"^(?:help|search|clear|allow|grant|block|what|where|why|how|can|could|read|run|take|"
                r"change|memory|performance|screen|semantic|workflow|history|permissions?|recent|"
                r"get me|give me|start|set up|put together|i could use|i would like|let['’]s)\b", body, re.I):
            return None
        elif (self.awaiting_name or self.extension is not None) and "?" not in text and not re.match(
                r"^(?:no|nah|wait|actually|sorry|i meant|name it|call it)\b", body, re.I):
            self.name = clean_name(body)
        if self.name:
            self.awaiting_name = False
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
        name = named_typo(body)
        if not name or Path(name).suffix:
            return None
        context.clear()
        return DocumentDraft(name, None, monotonic() + 180).advance(context)
    name = clean_name(match["name"]) if match["name"] else None
    if match["name"] and not name:
        return None
    if name and re.match(r"^(?:create|make) (?!me )", body, re.I) and (
            match["kind"].casefold() in KINDS or Path(name).suffix or name.startswith(".")):
        return None  # Keep established direct commands and type choices.
    ext = KINDS.get(match["kind"].casefold())
    if name and not ext:
        suffix = Path(name).suffix.casefold()
        if suffix and suffix not in KINDS.values():
            return None
        ext = suffix or None
    context.clear()
    return DocumentDraft(name, ext, monotonic() + 180).advance(context)


def document_question(text, context):
    """First-person requests can start a draft, never execute a write."""
    if len(text) > 300 or is_negated(text):
        return None
    match = re.fullmatch(r"(?:can|could) i (?:get|have) (.+)", request_body(text), re.I)
    if not match or RESERVED.search(outside_quotes(match[1])):
        return None
    request = START.fullmatch("i need " + match[1])
    if not request:
        return None
    name = clean_name(request["name"]) if request["name"] else None
    if request["name"] and not name:
        return None
    extension = KINDS.get(request["kind"].casefold())
    if name and (extension or Path(name).suffix):
        return None
    context.clear()
    return DocumentDraft(name, extension, monotonic() + 180).advance(context)
