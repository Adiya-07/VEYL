"""Conversational and canonical read-only discovery commands."""
import re

from .discovery import ALIASES, EXTENSIONS, SearchQuery, discover
from .language import _TOKEN, _unquote
from .nlu import request_body, is_negated, outside_quotes
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE
from .routing_types import NEEDS_UNDERSTANDING

# Fixed, quoted canonical representation for reviewed semantic proposals.
_FIELDS = (("kind", "type"), ("query", "about"), ("contains", "containing"),
           ("modified", "modified"), ("created", "created"), ("min_size", "at least"), ("folder", "in"))
_CANONICAL = re.compile("discover files" + "".join(
    rf'(?: {label} "(?P<{name}>[^"\r\n]+)")?' for name, label in _FIELDS), re.I)
_LEAD = re.compile(r"^(?:find|search for|show(?: me)?|locate|where(?:'s| is| are)|look for)\s+(.+)$", re.I)
_KIND = "|".join(re.escape(s) for s in sorted(set(ALIASES) | set(EXTENSIONS), key=len, reverse=True))
_PREFIX_TYPE = re.compile(rf"^(?P<kind>\.?(?:{_KIND}))(?:\s+files?)?(?:\s+|$)", re.I)
_SUFFIX_TYPE = re.compile(rf"(?:^|\s)(?P<kind>\.?(?:{_KIND}))$", re.I)
_TIME = r"(?:today|yesterday|recently|(?:last|past) week|(?:last|past|within) \d{1,3} days?)"
_MODIFIED = re.compile(rf"\s+(?:that (?:was|were) |i )?(?:last )?(?P<date_kind>created|made|modified|edited|updated|changed)(?:\s+in the|\s+in|\s+the)?\s+(?P<value>{_TIME})\.?$", re.I)
_SIZE = re.compile(r"\s+(?:at least|larger than|over|bigger than)\s+(?P<value>\d{1,9}(?:\.\d{1,3})?\s*(?:gib|mib|kib|gb|mb|kb|b))$", re.I)
_CONTENT = re.compile(r"\s+(?:that |which )?(?:contains?|containing|with text)\s+(?P<value>.+)$", re.I)
_FOLDER = re.compile(rf"\s+(?:in|inside) (?P<folder>{_TOKEN})$", re.I)
_UNSUPPORTED_ACCESS = re.compile(r"\b(?:opened|accessed|used|viewed|read)\s+(?:recently|yesterday|today|last|in|within|over)\b", re.I)
_SEARCH_CUE = re.compile(r"\b(?:created|made|modified|edited|updated|changed|contains?|containing|about|larger than|bigger than|large|recently)\b", re.I)
_COMPOUND = re.compile(r"\b(?:then|delete|remove|rename|move|copy|convert|overwrite|launch|close|merge|zip|extract)\b", re.I)


def render_query(query):
    query.validate()
    parts = ["discover files"]
    for name, label in _FIELDS:
        value = getattr(query, name)
        if value:
            if '"' in value or any(ord(c) < 32 for c in value):
                raise ValueError("Discovery values must be valid literal text.")
            parts.append(f'{label} "{value}"')
    return " ".join(parts)


def parse_discovery(text):
    if is_negated(text):
        return None
    body = request_body(text)
    canonical = _CANONICAL.fullmatch(body)
    if canonical:
        return SearchQuery(**{k: v or "" for k, v in canonical.groupdict().items()}).validate()
    if body.lower().startswith("discover files"):
        raise ValueError("Specify a file type, topic, contents, modified date or minimum size.")
    lead = _LEAD.fullmatch(body)
    if not lead:
        return None
    tail = lead[1].strip()
    if _UNSUPPORTED_ACCESS.search(outside_quotes(tail)):
        raise ValueError("Last-opened history is not reliable across platforms. Search by modification time instead.")
    if _COMPOUND.search(outside_quotes(tail)):
        return None
    values = {}
    # The scope is consumed only when a literal trailing folder exists.
    scope = _FOLDER.search(tail)
    if scope:
        values["folder"] = _unquote(scope["folder"])
        tail = tail[:scope.start()]
    for _ in range(2):
        match = _MODIFIED.search(tail)
        if match:
            key = "created" if match["date_kind"].lower() in {"created", "made"} else "modified"
            if key in values:
                raise ValueError("Use a single date range per filter.")
            values[key] = match["value"]
            tail = tail[:match.start()]
            continue
        match = _SIZE.search(tail)
        if match:
            values["min_size"] = match["value"]
            tail = tail[:match.start()]
            continue
        break
    content = _CONTENT.search(tail)
    if content:
        values["contains"] = _unquote(content["value"])
        tail = tail[:content.start()]
    tail = re.sub(r"^(?:that |the |my |our |all |every |some )+", "", tail, flags=re.I)
    if re.match(r"large\s+", tail, re.I):
        values["min_size"] = "large"
        tail = re.sub(r"^large\s+", "", tail, flags=re.I)
    type_match = _PREFIX_TYPE.match(tail)
    if type_match and type_match["kind"].casefold() not in {"file", "files"}:
        values["kind"] = type_match["kind"]
        tail = tail[type_match.end():].strip()
    else:
        type_match = _SUFFIX_TYPE.search(tail)
        if type_match:
            values["kind"] = type_match["kind"]
            tail = tail[:type_match.start()].strip()
        else:
            tail = re.sub(r"^files?\s*", "", tail, flags=re.I)
    topic = re.sub(r"^(?:about|related to|named|with name)\s+", "", tail, flags=re.I).strip()
    topic = _unquote(topic)
    if topic:
        values["query"] = topic
    # Do not steal exact-name or existing exact extension searches. Only
    # clear discovery cues, or a type plus topic/filter, use ranked search.
    has_filter = bool(values.get("created") or values.get("contains") or values.get("modified") or values.get("min_size"))
    explicit = bool(re.search(r"\b(?:about|related to)\b", outside_quotes(lead[1]), re.I))
    if not has_filter and not explicit and not (values.get("kind") and topic):
        return None
    if topic and not has_filter and not explicit and re.search(r"\.[A-Za-z0-9]{1,12}$", topic):
        return None
    if re.search(r"\b(?:created|made|modified|edited|updated|changed|larger|bigger|contains|containing|recently|whose|mention\w*|which)\b",
                 outside_quotes(tail), re.I):
        return NEEDS_UNDERSTANDING
    return SearchQuery(**values).validate()


def run_discovery_command(text, context, *, policy=None, workspace=None, defer_unmatched=False):
    try:
        query = parse_discovery(text)
        if query is NEEDS_UNDERSTANDING:
            return query if defer_unmatched else "Clarify the discovery filters."
        if query is None:
            lead = _LEAD.fullmatch(request_body(text))
            if lead and not re.fullmatch(_TOKEN, lead[1].strip()) and _SEARCH_CUE.search(outside_quotes(lead[1])):
                return NEEDS_UNDERSTANDING if defer_unmatched else "Clarify the discovery filters."
            return None
        # A new discovery replaces any previous verified file selection.
        context.clear()
        result = discover(query, policy=AccessPolicy.load() if policy is None else policy,
                          workspace=DEFAULT_WORKSPACE if workspace is None else workspace)
        context.remember_discovery(result)
        return result.describe()
    except (OSError, ValueError, RuntimeError) as exc:
        context.clear()
        return f"Discovery refused: {exc}"
