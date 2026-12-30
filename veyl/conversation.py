"""Local follow-ups and optional embedding suggestions for the shared router."""
from functools import lru_cache
import os
from pathlib import Path
import re
from time import monotonic

from .nlu import request_body, outside_quotes, valid_component, is_request_question
from .understanding import (Dialogue, Interpretation, fallback_allowed, _REFERENCES,
                            _explicit_verbs, _EXPLICIT_ACTION)

SOURCE = r'(?:"[^"]+"|[\w.-]+\.[a-z0-9]{1,12}|it|that|this|(?:that|this) (?:document|file|photo|image|pdf)|the (?:last file|file we just worked on))'
PARTIAL = re.compile(rf'(rename|copy|move|convert)(?: ({SOURCE}))?(?: (?:to|into|as))?', re.I)
DEST = re.compile(r'(copy|move) (?:to|into) ("[^"]+"|[\w.-]+)', re.I)
# A semantic prediction may suggest a dialogue, never delete or change access.
ALLOWED = {"copy", "move", "rename", "locate", "create_file", "create_folder", "list"}
REFERENT = re.compile(r"\b(?:that file|this file|that document|this document|it|this|that|the last file)\b", re.I)
FILE = re.compile(r'(?<![\w./\\-])[\w-]+(?:\.[\w-]+)+(?![\w./\\-])')


@lru_cache(maxsize=1)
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
        mode = "minilm" if Path(directory).is_dir() else "off"
    return mode, directory


def semantic_status():
    mode, directory = settings()
    if mode not in ("lexical", "minilm"):
        return "Semantic suggestions off. Local parsing and Ollama fallback remain available."
    model, error = engine(mode, directory)
    return f"{mode} unavailable ({error}). Using normal routing." if model is None else f"{mode} ready. Suggestions require review."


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
    if mode not in ("lexical", "minilm"):
        return None
    from .intent_lab import blocked_reason
    if blocked_reason(text) or re.search(r"\b(?:delete|trash|remove|access|grant|deny|restrict|recycle|discard|archive|bundle|zip|unzip|pack|compress|extract|permissions?|screen|controls?)\b", outside_quotes(text), re.I):
        return None
    verbs = _explicit_verbs(text)
    if any(not (_EXPLICIT_ACTION[verb] & ALLOWED) for verb in verbs):
        return None
    model, _ = engine(mode, directory)
    if model is None:
        return None
    refs = list(REFERENT.finditer(outside_quotes(text)))
    verified = False
    if len(refs) == 1 and not FILE.search(text) and context.path is not None:
        try:
            context.resolve()
            verified = True
        except (ValueError, OSError):
            pass
    proposal = model.predict(text, followup=verified)
    if proposal.intent not in ALLOWED or any(proposal.intent not in _EXPLICIT_ACTION[v] for v in verbs):
        return None
    intent = {"list": "list_folder"}.get(proposal.intent, proposal.intent)
    # Only reuse one explicit reference or unambiguous literal. Never infer a
    # filename from the embeddings, or silently invent a destination.
    slots = {}
    if intent == "create_file":
        from .creation_dialogue import clean_name
        # Reuse an explicit title only. Review remains mandatory for inferred actions.
        labels = list(re.finditer(r"\b(?:called|named|titled) ", outside_quotes(text), re.I))
        if len(labels) == 1:
            name = clean_name(text[labels[0].end():].strip())
            if name:
                slots["name"] = name
    if intent in {"copy", "move", "rename", "locate"}:
        refs = REFERENT.findall(outside_quotes(text))
        files = FILE.findall(outside_quotes(text))
        if len(refs) + len(files) == 1 and '"' not in text and "/" not in text and "\\" not in text:
            if files and re.search(r'\b' + re.escape(files[0]) + r'\b', text):
                slots["source"] = files[0]
            elif refs:
                try:
                    context.resolve(write=intent in {"rename", "move"})
                    slots["source"] = "it"
                except (OSError, ValueError):
                    pass
    if intent in {"copy", "move", "rename"} and slots.get("source"):
        # Keep the exact final destination only if it follows the source.
        delimiter = r"(?:to|as|new name|called|named)" if intent == "rename" else r"(?:to|into|in|inside|under)"
        end = re.search(rf'\b{delimiter} ("[^"]+"|[\w-]+)$', text.strip().rstrip('!?'), re.I)
        if end and end.start() > text.find(files[0] if files else refs[0]):
            value = end[1].strip('"')
            if valid_component(value) and value.lower() not in {"there", "it", "this", "that", "here", "somewhere"}:
                slots["name" if intent == "rename" else "folder"] = value
    try:
        return offer(context, dispatch, intent, slots, inferred=True)
    except ValueError:
        context.language_dialogue = None
        return None
