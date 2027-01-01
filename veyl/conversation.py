"""Local follow-ups and optional embedding suggestions for the shared router."""
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
from time import monotonic

from .nlu import request_body, outside_quotes, valid_component, is_request_question, is_negated
from .understanding import (Dialogue, Interpretation, fallback_allowed, _REFERENCES, _literal_slot,
                            _explicit_verbs, _EXPLICIT_ACTION, _NEW_COMMAND)

SOURCE = r'(?:"[^"]+"|[\w.-]+\.[a-z0-9]{1,12}|it|that|this|(?:that|this) (?:document|file|photo|image|pdf)|the (?:last file|file we just worked on))'
PARTIAL = re.compile(rf'(rename|copy|move|convert)(?: ({SOURCE}))?(?: (?:to|into|as))?', re.I)
DEST = re.compile(r'(copy|move) (?:to|into) ("[^"]+"|[\w.-]+)', re.I)
# A semantic prediction may suggest a dialogue, never delete or change access.
ALLOWED = {"copy", "move", "rename", "locate", "create_file", "create_folder", "list"}
REFERENT = re.compile(r"\b(?:" + "|".join(re.escape(value) for value in sorted(_REFERENCES, key=len, reverse=True)) + r")\b", re.I)
QUOTED = re.compile(r"""(?<!\w)(?:"([^"\r\n]+)"|'([^'\r\n]+)')(?!\w)""")
FILE = re.compile(r'(?<![\w./\\-])[\w-]+(?:\.[\w-]+)+(?![\w./\\-])')


@lru_cache(maxsize=4)
def engine(backend, directory):
    from .intent_lab import IntentLab
    try:
        return IntentLab(backend, directory, contextual=True), None
    except Exception as exc:
        # Cache a missing optional dependency, never cache a user's request.
        return None, type(exc).__name__


def settings():
    directory = os.getenv("VEYL_MINILM_DIR") or str(Path(__file__).resolve().parents[1] / ".veyl-models" / "all-MiniLM-L6-v2")
    mode = os.getenv("VEYL_SEMANTIC", "auto").casefold()
    if mode == "auto":
        mode = "hybrid" if Path(directory).is_dir() else "fast"
    return mode, directory


def semantic_status():
    mode, directory = settings()
    if mode not in ("fast", "hybrid", "lexical", "minilm"):
        return "Semantic suggestions off. Local parsing and Ollama fallback remain available."
    if mode == "hybrid":
        primary, _ = engine("minilm", directory)
        fast, error = engine("fast", "")
        if primary is not None:
            return "minilm ready. Local text fallback available; suggestions require review." if fast is not None else "minilm ready."
        return "MiniLM unavailable. Local text classifier ready." if fast is not None else f"Local classifier unavailable ({error})."
    model, error = engine(mode, directory)
    return f"{mode} unavailable ({error}). Using normal routing." if model is None else f"{mode} ready. Suggestions require review."


def predict_candidate(mode, directory, text, verified):
    # Preserve MiniLM's existing behaviour in explicit minilm mode. In auto
    # mode its abstentions can use the standard-library classifier; competing
    # predictions are never silently resolved by comparing unrelated scores.
    if mode != "hybrid":
        model, _ = engine(mode, directory)
        return (model.predict(text, followup=verified),) if model is not None else ()
    primary, _ = engine("minilm", directory)
    fast, _ = engine("fast", "")
    first = primary.predict(text, followup=verified) if primary else None
    second = fast.predict(text, followup=verified) if fast else None
    return tuple(p for p in (first, second) if p is not None)


def literal_arguments(intent, text, context):
    """Extract only unambiguous roles using the original request, never embeddings."""
    body = request_body(text)
    raw = outside_quotes(body)
    slots = {}
    if intent in {"create_file", "create_folder"}:
        from .creation_dialogue import clean_name, KINDS
        labels = list(re.finditer(r"\b(?:called|named|titled|with the (?:name|title)) ", raw, re.I))
        if len(labels) == 1:
            name = clean_name(body[labels[0].end():].strip())
            if name:
                if intent == "create_file":
                    # The type is a literal phrase before the filename, not an
                    # embedding prediction. A conflicting suffix needs clarification.
                    prefix = raw[:labels[0].start()]
                    kinds = {ext for kind, ext in KINDS.items()
                             if re.search(r"\b" + re.escape(kind) + r"\b", prefix, re.I)}
                    if len(kinds) == 1:
                        ext = kinds.pop()
                        if Path(name).suffix and Path(name).suffix.casefold() != ext:
                            raise ValueError("The filename extension conflicts with the requested type. Which type do you want?")
                        if not Path(name).suffix:
                            name += ext
                slots["name"] = name
        return slots

    # A trailing role marker must precede exactly one quoted literal or
    # one bare token. Unquoted multi-word destinations remain questions.
    delimiter = (r"to|as|new name|called|named|title" if intent == "rename"
                 else r"to|into|in|inside|under")
    ends = list(re.finditer(rf"\b(?:{delimiter})\b", raw, re.I))
    end = None
    for marker in reversed(ends):
        tail = body[marker.end():].strip()
        quoted = QUOTED.fullmatch(tail)
        if quoted:
            value = quoted[1] or quoted[2]
        elif re.fullmatch(r"[\w.= -]+", tail) and " " not in tail:
            value = tail
        else:
            continue
        if valid_component(value) and value.casefold() not in _REFERENCES | {"there", "here", "somewhere", "folder", "directory"}:
            end = marker
            slots["name" if intent == "rename" else "folder"] = value
            break
    if intent == "list_folder":
        return {k: v for k, v in slots.items() if k == "folder"}
    source_text = body[:end.start()] if end else body
    source_raw = outside_quotes(source_text)
    refs = list(REFERENT.finditer(source_raw))
    files = [(m.start(), m.group()) for m in FILE.finditer(source_raw)]
    quotes = [(m.start(), m[1] or m[2]) for m in QUOTED.finditer(source_text)]
    # A quoted value with no extension may be a destination name or target
    # title; don't silently choose it as a source. It can be supplied as a reply.
    files.extend((pos, val) for pos, val in quotes if Path(val).suffix and val.casefold() not in _REFERENCES)
    if len(files) + len(refs) == 1:
        if files:
            value = files[0][1]
            # For an unquoted path the token matcher can see a fragment.
            if all(c not in source_raw for c in ("/", "\\")):
                slots["source"] = value
        elif refs:
            try:
                path = context.resolve(write=intent in {"rename", "move"})
            except (ValueError, OSError):
                pass
            else:
                if refs[0].group().casefold().endswith(" pdf") and path.suffix.casefold() != ".pdf":
                    raise ValueError("The current file is not a PDF. Specify which PDF you mean.")
                slots["source"] = "it"
    # Locate only needs its source; a trailing 'in Work' is not an
    # established locate scope, so never silently ignore a supplied scope.
    if intent == "locate":
        if end:
            return {}
        return {k: v for k, v in slots.items() if k == "source"}
    return slots


@dataclass
class IntentChoice:
    options: tuple[str, ...]
    original: str
    dispatch: object
    expires: float

    def prompt(self):
        choices = [f"{i}. {intent.replace('_', ' ')}" for i, intent in enumerate(self.options, 1)]
        return "I see more than one possible action. Which do you mean?\n" + "\n".join(choices) + "\nChoose an action or cancel. Nothing has changed."

    def reply(self, text, context):
        context.language_dialogue = None
        if monotonic() > self.expires:
            return "Request expired. No action taken."
        value = text.strip().casefold().rstrip(".!")
        if value in {"cancel", "no", "never mind", "stop"} or is_negated(text):
            return "Request cancelled."
        value = re.sub(r"^(?:no[, ]+|actually[, ]+|i meant |i mean |option |number )+", "", value)
        if value.isdigit() and len(value) <= 2 and 1 <= int(value) <= len(self.options):
            chosen = self.options[int(value)-1]
        else:
            chosen = next((i for i in self.options if i.replace("_", " ") == value), None)
        if chosen:
            slots = literal_arguments(chosen, self.original, context)
            return offer(context, self.dispatch, chosen, slots, inferred=True)
        if _NEW_COMMAND.match(value):
            return None
        context.language_dialogue = self
        return self.prompt()


def offer(context, dispatch, intent, values, *, inferred=False):
    plan = Interpretation(intent, tuple(values.items()))
    context.file_choice = None
    context.language_dialogue = Dialogue(plan, dispatch, monotonic() + 180)
    prefix = f"Did you mean {intent.replace('_', ' ')}? " if inferred else ""
    return prefix + context.language_dialogue.prompt()


def partial_request(text, context, dispatch):
    body = request_body(text)
    # A literal named "copy" must never silently replace a verified copy.
    transfer = re.fullmatch(
        r'(move|copy|put|shift|relocate|duplicate|make a copy of|put a copy of) '
        r'(the copy|that copy|the duplicate|it|that file|this file|the last file)'
        r' (?:to|in|into|under) ("[^"]+"|[\w-]+)', body, re.I)
    if transfer and text.rstrip().endswith("?") and not is_request_question(text):
        return "No action taken. Ask directly to move or copy a file."
    if transfer and fallback_allowed(text):
        verb, ref, dest = transfer.groups()
        copied = ref.casefold() in {"the copy", "that copy", "the duplicate"}
        if copied and context.last_change != "copy_file":
            return "Which copy do you mean? Give its exact filename."
        action = "copy" if "copy" in verb.lower() or verb.lower() == "duplicate" else "move"
        if copied or verb.lower() in {"make a copy of", "put a copy of"} or ref.lower() == "the last file":
            try:
                context.resolve(write=action == "move")
            except (OSError, ValueError):
                return "I can't verify the last file. Specify the exact filename."
            folder = dest.strip('"')
            if not valid_component(folder) or folder.lower() in {"it", "there", "here", "this", "that"}:
                return offer(context, dispatch, action, {"source": "it"})
            return dispatch(Interpretation(action, (("source", "it"), ("folder", folder))).command())
    match = PARTIAL.fullmatch(body)
    dest = DEST.fullmatch(body)
    if not (match or dest) or not fallback_allowed(text):
        return None
    intent = (match or dest)[1].lower()
    slots = {}
    if dest:
        folder = dest[2].strip('"')
        if not valid_component(folder):
            return None
        slots["folder"] = folder
    elif match[2]:
        source = match[2].strip('"')
        if source.casefold() in _REFERENCES:
            if match[2].startswith('"'):
                return None
            try:
                context.resolve(write=intent in {"rename", "move"})
                slots["source"] = "it"
            except (ValueError, OSError):
                pass
        elif valid_component(source):
            slots["source"] = source
        else:
            return None
    return offer(context, dispatch, intent, slots)


def semantic_request(text, context, dispatch):
    mode, directory = settings()
    if mode not in ("fast", "hybrid", "lexical", "minilm"):
        return None
    from .intent_lab import blocked_reason
    # A narrow candidate model must not steal desktop/media/bulk operations
    # handled by the full interpreter.
    if re.search(r"\b(?:foreground|background|window|windows|app|application|calculator|notepad|"
                 r"merge|combine|join|those pdfs|those files|selected files|selected pdfs|"
                 r"resize|crop|rotate|flip|trim|convert|export|play|pause|brightness|volume|edit|whose|mention|modified|edited|yesterday|today)\b",
                 outside_quotes(text), re.I):
        return None
    if re.search(r"\b(?:i (?:have )?already|i just (?:saved|copied|moved|renamed|created))\b", outside_quotes(text), re.I):
        return None
    if blocked_reason(text) or re.search(r"\b(?:delete|trash|remove|access|grant|deny|restrict|recycle|discard|archive|bundle|zip|unzip|pack|compress|extract|permissions?|screen|controls?)\b", outside_quotes(text), re.I):
        return None
    verbs = _explicit_verbs(text)
    if any(not (_EXPLICIT_ACTION[verb] & ALLOWED) for verb in verbs):
        return None
    refs = list(REFERENT.finditer(outside_quotes(text)))
    verified = False
    if len(refs) == 1 and not FILE.search(text) and context.path is not None:
        try:
            context.resolve()
            verified = True
        except (ValueError, OSError):
            pass
    proposals = predict_candidate(mode, directory, text, verified)
    options = tuple(dict.fromkeys({"list": "list_folder"}.get(p.intent, p.intent) for p in proposals
                                  if p.intent in ALLOWED and all(p.intent in _EXPLICIT_ACTION[v] for v in verbs)))
    if not options:
        return None
    if len(options) > 1:
        context.file_choice = None
        preference = getattr(context, "transfer_preference", None)
        if preference in options and {"move", "copy"}.issubset(options):
            options = tuple(sorted(options, key=lambda option: option != preference))
        context.language_dialogue = IntentChoice(options, text, dispatch, monotonic() + 180)
        return context.language_dialogue.prompt()
    intent = options[0]
    try:
        slots = literal_arguments(intent, text, context)
        if mode in {"fast", "hybrid"} and intent in {"copy", "move", "rename", "locate"} and "source" not in slots:
            # An unanchored transfer prediction can confuse an implied goal
            # with an unrelated request. Let the full model ground bare names.
            return None
        if mode in {"fast", "hybrid"} and intent == "list_folder" and "folder" not in slots:
            return None
        for key, value in slots.items():
            _literal_slot(key, value)
    except ValueError as exc:
        return str(exc) + " No action taken."
    try:
        return offer(context, dispatch, intent, slots, inferred=True)
    except ValueError:
        context.language_dialogue = None
        return None
