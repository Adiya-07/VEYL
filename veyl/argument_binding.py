"""Bind common file roles from the request alone. No model paths or filesystem reads."""
import re

from .nlu import outside_quotes, request_body
from .understanding import OPERATIONS, _FORMATS, _REFERENCES, _span

LOCAL = frozenset({"rename", "move", "copy", "locate", "create_file", "create_folder",
                   "compress", "convert"})
# Each destination has to be a complete quoted string or one literal token.
TAIL = r'\s+("[^"]+"|\'[^\']+\'|[\w=-]+(?:\.[\w-]+)*)$'


def bind(intent, text):
    from .conversation import FILE, QUOTED, REFERENT

    if intent not in LOCAL:
        raise ValueError("This operation requires the full proposal schema.")
    body = request_body(text)
    raw = outside_quotes(body)
    if any(c in raw for c in "/\\") or re.search(
            r"\b(?:already|previously|usually|yesterday|used to|managed to|last night|"
            r"finished|myself|has been|have been|just (?:made|moved|copied|renamed))\b", raw, re.I):
        raise ValueError("Specify one current request with simple names.")
    slots = {}
    role = {
        "rename": ("name", r"to|as|called|named|new name"),
        "move": ("folder", r"to|into|inside|under|in"),
        "copy": ("folder", r"to|into|inside|under|in"),
        "create_file": ("name", r"called|named|titled"),
        "create_folder": ("name", r"called|named|titled"),
        "convert": ("format", r"to|as|in|into"),
    }.get(intent)
    prefix = body
    if role:
        key, markers = role
        for marker in reversed(list(re.finditer(rf"\b(?:{markers})\b", raw, re.I))):
            tail = body[marker.end():]
            if key == "format":
                tail = re.sub(r"^\s+(?:an? )?", " ", tail, flags=re.I)
                tail = re.sub(r" format$", "", tail, flags=re.I)
            match = re.fullmatch(TAIL, tail)
            if not match:
                continue
            value = match[1].strip("\"'")
            if key == "format" and value.casefold() not in _FORMATS:
                continue
            slots[key] = value
            prefix = body[:marker.start()]
            break

    visible = outside_quotes(prefix)
    files = list(FILE.finditer(visible))
    quotes = list(QUOTED.finditer(prefix))
    refs = [m for m in REFERENT.finditer(visible)
            if not any(f.start() <= m.start() < f.end() for f in files)]
    if len(files) + len(quotes) + len(refs) > 1:
        raise ValueError("Ambiguous file reference.")
    if intent.startswith("create_"):
        if files or quotes or refs:
            raise ValueError("Specify the intended name separately.")
    elif files:
        slots["source"] = files[0].group()
    elif quotes:
        value = quotes[0][1] or quotes[0][2]
        if value.casefold() in _REFERENCES:
            raise ValueError("Quoted names cannot select context.")
        slots["source"] = value
    elif refs:
        slots["source"] = refs[0].group()

    # Action evidence cannot come from a filename, destination or quoted text.
    masked = FILE.sub(lambda m: " " * len(m.group()), visible)
    if intent == "convert" and "format" in slots:
        masked += raw[len(prefix):marker.end()]
    for cue in re.finditer(rf"\b(?:{OPERATIONS[intent].cue})\b", masked, re.I):
        if _span(text, cue.group(), outside=True):
            return {"intent": intent, "evidence": cue.group(), "slots": slots}
    raise ValueError("No independent action cue.")
