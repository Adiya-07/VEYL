"""Narrow, independent grounding for conversational single-operation requests."""
import json
import re

# Preserve literal spelling and spaces inside quoted filenames. Apostrophes in
# contractions do not start a quoted span.
_QUOTED = re.compile(r"""(?<!\w)(?:"[^"\r\n]*"|'[^'\r\n]*')(?!\w)""")
NEGATION = re.compile(r"\b(?:don['’]?t|do not|never|cancel|stop|instead of|not|hold off)\b", re.I)
_TOKEN = r"""(?:"[^"\r\n]+"|'[^'\r\n]+'|[^\s"']+)"""
_REF = r"(?:that file|this file|that one|this one|it)"
_SOURCE = rf"(?:{_REF}|{_TOKEN})"
_PREFIX = re.compile(
    r"^(?:(?:yo|hey|bro|bruh|please|pls|plz)[, ]+)*"
    r"(?:(?:can|could|would) you(?: please| just)? |(?:i (?:want|need) (?:you )?to|i wanna|i['’]d like (?:you )?to|lemme|let me) )?",
    re.I,
)
_TAIL = re.compile(r"(?:\s+(?:please|pls|plz|real quick|right now|for me|thanks))+$", re.I)
_GENERIC = frozenset({"a", "an", "the", "all", "everything", "anything", "both",
                      "them", "this", "that", "these", "those", "file", "files",
                      "folder", "folders", "directory", "directories"})
_EXTENSIONS = r"pdf|txt|docx|xlsx|csv|png|jpe?g|webp|mp4|mp3|wav|zip|py|json|md"
_REQUEST_QUESTION = re.compile(r"^(?:(?:yo|hey|bro|bruh|please|pls|plz)[, ]+)*(?:can|could|would) you\b", re.I)


def is_request_question(text):
    return bool(_REQUEST_QUESTION.match(text.strip()))


def outside_quotes(text):
    return _QUOTED.sub(lambda match: " " * len(match.group()), text)


def is_negated(text):
    return NEGATION.search(outside_quotes(text)) is not None


def request_body(text):
    """Remove only known request wrappers; never rewrite literal names."""
    text = text.strip()
    if not text or any(ord(c) < 32 for c in text):
        return ""
    fragments = []
    start = 0
    for quoted in _QUOTED.finditer(text):
        fragments.append(re.sub(r" +", " ", text[start:quoted.start()]))
        fragments.append(quoted.group())
        start = quoted.end()
    fragments.append(re.sub(r" +", " ", text[start:]))
    body = _PREFIX.sub("", "".join(fragments), count=1)
    # Preserve punctuation inside quotes; normalize terminal request punctuation.
    body = body.rstrip("!?").rstrip()
    if body.endswith(".") and _TAIL.search(body[:-1]):
        body = body[:-1]
    body = _TAIL.sub("", body).strip()
    return body


def strict_json(raw):
    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate model argument.")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=object_pairs)


def _literal(token):
    return token[1:-1] if token[:1] in {"'", '"'} else token


def valid_component(value):
    return (bool(value) and value == value.strip() and value not in {".", ".."}
            and not value.endswith(".") and not any(
                ord(c) < 32 or c in '<>:"/\\|?*' for c in value))


def _data(intent, target="", destination=""):
    return {"intent": intent, "target": target, "destination": destination}


def _usable(value):
    return bool(value.strip()) and value.casefold() not in _GENERIC


_SHORTHAND_CREATE = rf"(?:create|make) (?P<target>{_TOKEN})"
_COMMON = [
    ("rename", rf"(?:rename|change the name of) (?:the )?(?:file (?:called |named )?)?(?P<target>{_SOURCE}) (?:to|as) (?P<destination>{_TOKEN})"),
    ("rename", rf"change (?:the )?(?:file )?(?P<target>{_SOURCE})(?:'s)? name (?:to|as) (?P<destination>{_TOKEN})"),
    ("move", rf"(?:move|put|shift|relocate|transfer) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to|into|in) (?:the )?(?:folder )?(?P<destination>{_TOKEN})(?: folder)?"),
    ("copy", rf"(?:copy|duplicate|make a copy of) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to|into|in) (?:the )?(?:folder )?(?P<destination>{_TOKEN})(?: folder)?"),
    ("delete", rf"(?:delete|remove|trash|get rid of|recycle) (?:the )?(?:file )?(?P<target>{_SOURCE})"),
    ("delete", rf"(?:send|move|put) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to|in|into) (?:the )?recycle bin"),
    ("create_file", rf"(?:create|make|add) (?:a |an )?(?:new |empty |blank )?file (?:called |named )?(?P<target>{_TOKEN})"),
    ("create_file", _SHORTHAND_CREATE),
    ("create_folder", rf"(?:create|make|add) (?:a )?(?:new )?(?:folder|directory) (?:called |named )?(?P<target>{_TOKEN})"),
    ("list", rf"(?:list (?:the )?contents of|list directory|show(?: me)? (?:what(?:'s| is) in|the contents of)|what(?:'s| is) inside) (?P<target>{_TOKEN})"),
    ("locate", rf"(?:find|search for|where (?:is|are)|where can i find|locate|show me (?:the )?location of) (?:the )?(?:file )?(?P<target>{_SOURCE})(?: now)?"),
]
# Allow unquoted multiword filenames with explicit grammatical roles. Reject
# conjunctions, embedded operations and ambiguous role delimiters; quote literal
# names that contain those words.
_PHRASE = r"[\w][\w. -]{0,199}"
_PHRASES = [
    ("rename", rf"(?:rename|change the name of) (?:the )?(?:file (?:called |named )?)?(?P<target>{_PHRASE}) (?:to|as) (?P<destination>{_PHRASE})"),
    ("move", rf"(?:move|put|shift|relocate) (?:the )?(?:file (?:called |named )?)?(?P<target>{_PHRASE}) (?:to|into) (?:the )?(?:folder )?(?P<destination>{_PHRASE})"),
    ("copy", rf"(?:copy|duplicate) (?:the )?(?:file (?:called |named )?)?(?P<target>{_PHRASE}) (?:to|into) (?:the )?(?:folder )?(?P<destination>{_PHRASE})"),
    ("delete", rf"(?:delete|trash|remove) (?:the )?(?:file (?:called |named )?)?(?P<target>{_PHRASE})"),
    ("locate", rf"(?:find|search for|where is|where can i find|locate) (?:the )?(?:file (?:called |named )?)?(?P<target>{_PHRASE})"),
]
_PASSIVE_PHRASES = [
    ("rename", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_PHRASE}) (?:to be )?renamed (?:to|as) (?P<destination>{_PHRASE})"),
    ("move", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_PHRASE}) (?:to be )?moved (?:to|into) (?P<destination>{_PHRASE})"),
    ("copy", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_PHRASE}) (?:to be )?copied (?:to|into) (?P<destination>{_PHRASE})"),
]
_PHRASE_UNSAFE = re.compile(r"\b(?:and|or|then|also|if|unless|when|whether|to|into|as|from|in|rename|move|copy|delete|trash|remove|create|make|open|close|launch|page|pages|all|every|everything|anything|both|them|these|those|files|folders|directories)\b", re.I)

# Less typical constructions may use the model, but its exact action and
# argument ordering must agree with one of these independently parsed forms.
_EXTENDED = [
    ("rename", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to be )?renamed (?:to|as) (?P<destination>{_TOKEN})"),
    ("move", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to be )?moved (?:to|into) (?P<destination>{_TOKEN})"),
    ("copy", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to be )?copied (?:to|into) (?P<destination>{_TOKEN})"),
    ("delete", rf"i (?:want|need|would like) (?:the )?(?:file )?(?P<target>{_SOURCE}) (?:to be )?(?:deleted|removed|recycled)"),
]
_READS = {
    "recycle_bin": r"(?:(?:show(?: me)?|list|see|check|view) (?:the )?(?:recycle bin|deleted files|what i deleted)|what did i delete|where are my deleted files)",
    "undo_history": r"(?:show(?: me)?|list|view|check|see) (?:the )?undo (?:history|list)",
    "history": r"(?:show(?: me)?|list|view|check|see) (?:the |my )?(?:action )?history",
    "permissions": r"(?:show(?: me)?|list|view|check|see) (?:the |my )?permissions?",
}
_SEARCH = re.compile(
    rf"(?:find|search for|show(?: me)?|list) (?:all |every )?(?:\*?\.(?P<dot>[A-Za-z0-9]{{1,12}})|(?P<known>{_EXTENSIONS})) (?:files|documents)(?: (?:in|inside) (?P<folder>{_TOKEN}))?",
    re.I,
)
_PLURAL = re.compile(rf"(?:find|show(?: me)?|list) (?:all )?(?P<ext>{_EXTENSIONS})s", re.I)


def parse_intent(text, *, extended=False):
    """Return a grounded intent or None. No filesystem access or execution."""
    if is_negated(text):
        return None
    body = request_body(text)
    if not body:
        return None
    for intent, pattern in _READS.items():
        if re.fullmatch(pattern, body, re.I):
            return _data(intent)
    search = _SEARCH.fullmatch(body)
    if search:
        folder = _literal(search["folder"]) if search["folder"] else ""
        if folder and not _usable(folder):
            return None
        return _data("search", "*." + (search["dot"] or search["known"]).lower(), folder)
    plural = _PLURAL.fullmatch(body)
    if plural:
        return _data("search", "*." + plural["ext"].lower())
    for intent, pattern in _COMMON + (_EXTENDED if extended else []) + _PHRASES + (_PASSIVE_PHRASES if extended else []):
        match = re.fullmatch(pattern, body, re.I)
        if not match:
            continue
        target = _literal(match["target"])
        if match["target"].startswith(("'", '"')) and re.fullmatch(_REF, target, re.I):
            # A quoted name must not unexpectedly resolve as a pronoun.
            continue
        destination = _literal(match.groupdict().get("destination") or "")
        if (intent, pattern) in _PHRASES + _PASSIVE_PHRASES:
            if (any(_PHRASE_UNSAFE.search(value) for value in (target, destination))
                    or not valid_component(target) or (destination and not valid_component(destination))):
                continue
        if not _usable(target) or (destination and not _usable(destination)):
            continue
        if intent == "locate" and any(char in target for char in "*?"):
            continue
        if intent.startswith("create_"):
            if re.fullmatch(_REF, target, re.I):
                continue
            # Shorthand creation must contain an extension, not a guessed
            # extension or an implicit folder.
            if pattern == _SHORTHAND_CREATE and "." not in target.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]:
                continue
        if intent in {"move", "copy", "rename"} and re.fullmatch(_REF, destination, re.I):
            continue
        if intent in {"rename", "move", "copy", "delete", "create_file", "create_folder"}:
            if text.rstrip().endswith("?") and not _REQUEST_QUESTION.match(text.strip()):
                return None
        return _data(intent, target, destination)
    return None


_ORDINALS = {name: index for index, name in enumerate(
    ("first", "second", "third", "fourth", "fifth", "sixth", "seventh",
     "eighth", "ninth", "tenth"), 1)}
_PAGE = r"(?:[0-9]{1,7}(?:st|nd|rd|th)?|" + "|".join(_ORDINALS) + r")"
_PAGE_REF = rf"(?:page (?P<after>{_PAGE})|(?:the )?(?P<before>{_PAGE}) page)"
_TARGET = rf"(?: (?:of|in|from) (?P<target>{_SOURCE}))?"
_PDF_ROTATE = re.compile(
    rf"(?:rotate|turn) {_PAGE_REF}{_TARGET} (?:sideways )?(?:(?:by )?(?P<angle>90|180|270) degrees?(?: (?P<direction>clockwise|counterclockwise|left|right))?|(?P<side>clockwise|counterclockwise|left|right))",
    re.I,
)
_PDF_REMOVE = re.compile(rf"(?:remove|delete|get rid of) {_PAGE_REF}{_TARGET}", re.I)
_PDF_EXTRACT = re.compile(rf"(?:extract|pull out) pages (?P<start>{_PAGE}) (?:to|through) (?P<end>{_PAGE}){_TARGET}", re.I)
_PDF_COUNT = re.compile(rf"(?:how many pages (?:does|are in|in) (?P<first>{_SOURCE})(?: have)?|what is the page count of (?P<second>{_SOURCE}))", re.I)


def _page_number(value):
    value = value.casefold()
    return _ORDINALS[value] if value in _ORDINALS else int(re.sub(r"(?:st|nd|rd|th)$", "", value))


def _pdf_target(value):
    if value is None:
        return "it"
    literal = _literal(value)
    if re.fullmatch(_REF, literal, re.I):
        return None if value.startswith(("'", '"')) else "it"
    return literal if not re.search(r"\.[^/\\]+$", literal) or literal.casefold().endswith(".pdf") else None


def parse_pdf_intent(text):
    """Independently ground a model's page numbers, direction and PDF target."""
    if is_negated(text):
        return None
    body = request_body(text)
    for intent, pattern in (("pdf_rotate", _PDF_ROTATE), ("pdf_remove", _PDF_REMOVE),
                            ("pdf_extract", _PDF_EXTRACT), ("pdf_page_count", _PDF_COUNT)):
        match = pattern.fullmatch(body)
        if not match:
            continue
        if intent != "pdf_page_count" and text.rstrip().endswith("?") and not _REQUEST_QUESTION.match(text.strip()):
            return None
        fields = match.groupdict()
        target = _pdf_target(fields.get("target") or fields.get("first") or fields.get("second"))
        if target is None:
            return None
        result = {"intent": intent, "target": target}
        if intent in {"pdf_rotate", "pdf_remove"}:
            result["page"] = _page_number(fields["after"] or fields["before"])
        if intent == "pdf_rotate":
            angle = int(fields.get("angle") or 90)
            direction = (fields.get("direction") or fields.get("side") or "clockwise").casefold()
            result["angle"] = (360 - angle) if direction in {"counterclockwise", "left"} else angle
        if intent == "pdf_extract":
            result.update(start=_page_number(fields["start"]), end=_page_number(fields["end"]))
        return result
    return None
