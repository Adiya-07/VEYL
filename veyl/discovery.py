"""Bounded, read-only discovery by topic, content, type and metadata.

Ranked discovery is deliberately separate from exact filename resolution.
Document text is processed locally and never supplied to the language model.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
import zipfile

from .path_policy import AccessPolicy, PathDenied, file_identity, stat_identity

MAX_ENTRIES = 5000
MAX_RESULTS = 30
MAX_DOCUMENTS = 80
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_TEXT = 256_000
MAX_XML = 2 * 1024 * 1024
MAX_SECONDS = 12
FORMAT_GROUPS = {
    "document": frozenset({".pdf", ".txt", ".docx", ".md", ".rtf"}),
    "presentation": frozenset({".pptx", ".ppt", ".odp"}),
    "spreadsheet": frozenset({".xlsx", ".xls", ".csv", ".ods"}),
    "image": frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}),
    "video": frozenset({".mp4", ".mkv", ".avi", ".webm", ".mov"}),
    "audio": frozenset({".mp3", ".wav", ".flac", ".m4a", ".ogg"}),
    "archive": frozenset({".zip", ".7z", ".tar", ".gz"}),
}
ALIASES = {
    "file": "file", "files": "file", "document": "document", "documents": "document",
    "presentation": "presentation", "presentations": "presentation", "ppt": "presentation",
    "slides": "presentation", "slide deck": "presentation", "powerpoint": "presentation",
    "spreadsheet": "spreadsheet", "spreadsheets": "spreadsheet", "excel": "spreadsheet",
    "image": "image", "images": "image", "photo": "image", "photos": "image",
    "picture": "image", "pictures": "image", "video": "video", "videos": "video",
    "clip": "video", "clips": "video", "audio": "audio", "song": "audio", "songs": "audio",
    "archive": "archive", "archives": "archive", "pdfs": "pdf",
}
EXTENSIONS = frozenset(ext[1:] for exts in FORMAT_GROUPS.values() for ext in exts) | {
    "pdf", "pptx", "docx", "xlsx", "csv", "json", "py", "html", "xml", "log", "js", "css"}
TEXT_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".log", ".json", ".py", ".html", ".xml", ".js", ".css"})
OFFICE_EXTENSIONS = frozenset({".docx", ".pptx", ".xlsx"})
CONTENT_EXTENSIONS = TEXT_EXTENSIONS | OFFICE_EXTENSIONS | {".pdf"}
STOP_WORDS = frozenset("a an the my our your of for in about on and to with that this it file files document documents".split())
# Small, transparent lexical expansions. They are suggestions for read-only
# discovery, never a path-selection or mutation rule.
SYNONYMS = (
    frozenset({"assignment", "coursework", "homework"}),
    frozenset({"marks", "grades", "scores", "marksheet"}),
    frozenset({"college", "university", "campus"}),
    frozenset({"presentation", "slides", "slide", "deck", "ppt"}),
    frozenset({"budget", "finance", "expenses", "spending"}),
    frozenset({"invoice", "receipt", "bill"}),
    frozenset({"resume", "cv", "curriculum"}),
    frozenset({"meeting", "conference", "discussion"}),
    frozenset({"hackathon", "ideathon"}),
)


def file_type(value):
    raw = value.casefold().strip()
    key = raw.lstrip(".")
    if raw.startswith(".") and key in EXTENSIONS:
        return key
    if key in ALIASES:
        return ALIASES[key]
    if key in EXTENSIONS:
        return key
    raise ValueError("Choose a supported file type or extension.")


def modified_window(value, now=None):
    now = datetime.now() if now is None else now
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    key = value.strip().casefold()
    if key == "today":
        return today.timestamp(), now.timestamp()
    if key == "yesterday":
        return (today - timedelta(days=1)).timestamp(), today.timestamp()
    if key in {"last week", "past week"}:
        days = 7
    elif key == "recently":
        days = 7
    else:
        match = re.fullmatch(r"(?:last|past|within)\s+(\d{1,3})\s+days?", key)
        if not match or not 1 <= int(match[1]) <= 365:
            raise ValueError("Use today, yesterday, or the last 1–365 days.")
        days = int(match[1])
    return (now - timedelta(days=days)).timestamp(), now.timestamp()


def minimum_size(value):
    if value.strip().casefold() == "large":
        return 100 * 1024 * 1024
    match = re.fullmatch(r"(\d{1,9}(?:\.\d{1,3})?)\s*(b|kb|mb|gb|kib|mib|gib)", value.strip(), re.I)
    if not match:
        raise ValueError("Specify a size such as 50 MB or 100 MiB.")
    units = {"b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3,
             "kib": 1024, "mib": 1024**2, "gib": 1024**3}
    size = int(float(match[1]) * units[match[2].lower()])
    if not 0 < size <= 1024**4:
        raise ValueError("Size must be between one byte and one TiB.")
    return size


def _terms(value):
    # Split common camelCase names as well as separators and accents.
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return tuple(dict.fromkeys(t for t in re.findall(r"[^\W_]+", text.casefold())
                               if t not in STOP_WORDS))


def _alternatives(term):
    return next((group for group in SYNONYMS if term in group), frozenset({term}))


@dataclass(frozen=True)
class SearchQuery:
    query: str = ""
    kind: str = ""
    contains: str = ""
    modified: str = ""
    min_size: str = ""
    folder: str = ""
    created: str = ""

    def validate(self):
        for item in (self.query, self.kind, self.contains, self.modified, self.min_size, self.folder, self.created):
            if type(item) is not str or len(item) > 300 or any(ord(c) < 32 for c in item):
                raise ValueError("Invalid discovery argument.")
        if not any((self.query, self.kind, self.contains, self.modified, self.min_size, self.created)):
            raise ValueError("Specify a topic, content, type, modification time or size.")
        for value in (self.query, self.contains):
            if value and not 1 <= len(_terms(value)) <= 12:
                raise ValueError("Use one to twelve meaningful search words.")
        if self.kind:
            file_type(self.kind)
        if self.created:
            modified_window(self.created)
        if self.modified:
            modified_window(self.modified)
        if self.min_size:
            minimum_size(self.min_size)
        return self


@dataclass(frozen=True)
class SearchHit:
    path: Path
    identity: tuple
    modified: float
    score: int
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class SearchResults:
    hits: tuple[SearchHit, ...]
    total: int
    scanned: int
    content_skipped: int
    limited: bool
    scope: Path
    unknown_creation: int = 0

    def describe(self):
        if self.limited:
            head = f"Partial discovery: {len(self.hits)} displayed, {self.total} matches found so far."
        else:
            head = f"{self.total} matching file(s); {len(self.hits)} displayed."
        lines = [head, f"Scope: {self.scope}"]
        for i, hit in enumerate(self.hits, 1):
            when = datetime.fromtimestamp(hit.modified).strftime("%Y-%m-%d %H:%M")
            lines.append(f"{i}. {hit.path} | {hit.identity[2] / 1024:.1f} KiB | modified {when}"
                         f" | {', '.join(hit.reasons)}")
        if self.unknown_creation:
            lines.append(f"Creation time unavailable for {self.unknown_creation} file(s). "
                         "These were skipped. Try searching by modified date.")
        if self.content_skipped:
            lines.append(f"{self.content_skipped} document(s) could not be content-searched within the limits.")
        if self.hits:
            lines.append("Select explicitly with 'select result 1' or 'select results 1, 3'. No file is selected automatically.")
        if self.limited or self.content_skipped or self.total > len(self.hits):
            lines.append("Narrow the topic, type or folder for more complete results.")
        return "\n".join(lines)


def _read_snapshot(path, identity, policy):
    path = policy.check(path)
    if file_identity(path) != identity or identity[2] > MAX_DOCUMENT_BYTES:
        raise PathDenied("Document changed or exceeds discovery size.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if stat_identity(before) != identity:
            raise PathDenied("Document changed before reading.")
        data = stream.read(MAX_DOCUMENT_BYTES + 1)
        after = os.fstat(stream.fileno())
        if (len(data) > MAX_DOCUMENT_BYTES or stat_identity(after) != identity
                or before.st_ctime_ns != after.st_ctime_ns):
            raise PathDenied("Document changed while reading.")
    if file_identity(policy.check(path)) != identity:
        raise PathDenied("Document changed after reading.")
    return data


def _xml_text(xml, accepted_tags):
    """Extract selected text nodes without DTDs, entities or external XML."""
    from xml.parsers import expat
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    stack, parts = [], []
    total = elements = 0

    def reject(*_args):
        raise ValueError("DTD and entity declarations are not permitted.")

    def start(name, _attributes):
        nonlocal elements
        elements += 1
        if elements > 100000 or len(stack) >= 128:
            raise ValueError("Office XML nesting or element limit exceeded.")
        tag = "{" + name if "}" in name else name
        stack.append([] if tag in accepted_tags else None)

    def text(value):
        nonlocal total
        if stack and stack[-1] is not None:
            total += len(value)
            if total > MAX_TEXT:
                raise ValueError("Document text exceeds discovery limits.")
            stack[-1].append(value)

    def end(_name):
        value = stack.pop()
        if value:
            parts.append("".join(value))

    parser.StartDoctypeDeclHandler = reject
    parser.EntityDeclHandler = reject
    parser.ExternalEntityRefHandler = reject
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = start
    parser.CharacterDataHandler = text
    parser.EndElementHandler = end
    parser.Parse(xml, True)
    return parts


def _office_text(data, extension):
    with zipfile.ZipFile(BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 1000 or sum(info.file_size for info in entries) > 32 * 1024 * 1024:
            raise ValueError("Office package exceeds the search limits.")
        if any(info.flag_bits & 1 or "vbaproject" in info.filename.casefold() for info in entries):
            raise ValueError("Unsupported encrypted or macro-enabled package.")
        patterns = {
            ".docx": r"word/(?:document|header\d+|footer\d+)\.xml",
            ".pptx": r"ppt/slides/slide\d+\.xml",
            ".xlsx": r"xl/(?:sharedStrings\.xml|worksheets/sheet\d+\.xml)",
        }
        namespace = {
            ".docx": "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}",
            ".pptx": "{http://schemas.openxmlformats.org/drawingml/2006/main}",
            ".xlsx": "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}",
        }[extension]
        tags = {namespace + "t"}
        # Stored shared strings and inline text are searchable. Numeric cells
        # are intentionally excluded rather than mistaking shared-string IDs
        # or formula caches for literal document text.
        names = set()
        parts, total, bytes_read = [], 0, 0
        for info in entries:
            if not re.fullmatch(patterns[extension], info.filename):
                continue
            if info.filename in names or info.file_size > MAX_XML or bytes_read + info.file_size > MAX_DOCUMENT_BYTES:
                raise ValueError("Office XML exceeds discovery limits.")
            names.add(info.filename)
            with archive.open(info) as stream:
                xml = stream.read(MAX_XML + 1)
            bytes_read += len(xml)
            if len(xml) > MAX_XML:
                raise ValueError("Office XML exceeds discovery limits.")
            extracted = _xml_text(xml, tags)
            total += sum(len(value) + 1 for value in extracted)
            if total > MAX_TEXT:
                raise ValueError("Document text exceeds discovery limits.")
            parts.extend(extracted)
        return " ".join(parts)


def _pdf_text(data, timeout):
    # Parse untrusted PDF bytes in a short-lived worker, not in the GUI or
    # model process. Pass only a verified byte snapshot, never a file path.
    try:
        result = subprocess.run([sys.executable, "-m", "veyl.discovery_worker"],
                                input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=max(.1, min(2.5, timeout)), check=False, shell=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("PDF content extraction unavailable or timed out.") from exc
    if result.returncode or len(result.stdout) > 4 * MAX_TEXT:
        raise ValueError("PDF content extraction was incomplete.")
    return result.stdout.decode("utf-8")


def _content(path, identity, policy, deadline):
    data = _read_snapshot(path, identity, policy)
    extension = path.suffix.casefold()
    if extension in TEXT_EXTENSIONS:
        text = data.decode("utf-8-sig")
        if "\x00" in text or len(text) > MAX_TEXT:
            raise ValueError("Text exceeds search limits or is not plain text.")
        return text
    if extension in OFFICE_EXTENSIONS:
        return _office_text(data, extension)
    if extension == ".pdf":
        return _pdf_text(data, deadline - monotonic())
    raise ValueError("Content format is unsupported.")


def _scope(folder, workspace, policy):
    if not folder:
        return policy.check(workspace)
    path = Path(folder).expanduser()
    workspace = Path(workspace)
    return policy.check(path if path.is_absolute() else workspace / path)


def creation_time(path):
    info = path.stat()
    return getattr(info, "st_birthtime", info.st_ctime if os.name == "nt" else None)


def discover(query, policy=None, workspace=None, *, now=None):
    query.validate()
    policy = AccessPolicy.load() if policy is None else policy
    if workspace is None:
        from .path_policy import DEFAULT_WORKSPACE
        workspace = DEFAULT_WORKSPACE
    root = _scope(query.folder, workspace, policy)
    if not root.is_dir():
        raise PathDenied("Search scope must be an approved directory.")
    kind = file_type(query.kind) if query.kind else "file"
    suffixes = FORMAT_GROUPS.get(kind, frozenset({"." + kind})) if kind != "file" else None
    start, end = modified_window(query.modified, now) if query.modified else (float("-inf"), float("inf"))
    created_window = modified_window(query.created, now) if query.created else None
    unknown_creation = 0
    min_bytes = minimum_size(query.min_size) if query.min_size else 0
    topic_terms, required = _terms(query.query), _terms(query.contains)
    # Precompute static lexical work once per query rather than per file.
    alternatives = {term: _alternatives(term) for term in topic_terms}
    root_tokens = set(_terms(root.name))
    deadline = monotonic() + MAX_SECONDS
    queue = [root]
    scanned = read_count = read_bytes = skipped = 0
    limited = False
    hits = []
    while queue:
        if scanned >= MAX_ENTRIES or monotonic() >= deadline:
            limited = True
            break
        try:
            directory = policy.check(queue.pop())
            folder_tokens = set(_terms(str(directory.relative_to(root)))) | root_tokens
            with os.scandir(directory) as entries:
                for entry in entries:
                    if scanned >= MAX_ENTRIES or monotonic() >= deadline:
                        limited = True
                        break
                    scanned += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            path = policy.check(entry.path)
                            if path.is_dir():
                                queue.append(path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        # Types that cannot match need no expensive path
                        # resolution. Every possible hit still gets checked.
                        if suffixes is not None and Path(entry.name).suffix.casefold() not in suffixes:
                            continue
                        path = policy.check(entry.path)
                        if not path.is_file() or (suffixes is not None and path.suffix.casefold() not in suffixes):
                            continue
                        identity = file_identity(path)
                        modified = identity[3] / 1e9
                        if not start <= modified < end or identity[2] < min_bytes:
                            continue
                        if created_window:
                            born = creation_time(path)
                            if born is None:
                                unknown_creation += 1
                                continue
                            if not created_window[0] <= born < created_window[1]:
                                continue
                        name_tokens = set(_terms(path.stem))
                        path_tokens = folder_tokens | name_tokens
                        # A topic may match the filename, its folder, or local
                        # document text. Explicit contains always reads content.
                        missing = [t for t in topic_terms if not (alternatives[t] & path_tokens)]
                        body = set()
                        needs_content = bool(required or missing)
                        if needs_content:
                            if path.suffix.casefold() not in CONTENT_EXTENSIONS:
                                if required:
                                    skipped += 1
                                continue
                            if (identity[2] > MAX_DOCUMENT_BYTES or read_count >= MAX_DOCUMENTS
                                    or read_bytes + identity[2] > MAX_TOTAL_BYTES
                                    or monotonic() >= deadline):
                                skipped += 1
                                limited = True
                                if monotonic() >= deadline:
                                    break
                                continue
                            read_count += 1
                            read_bytes += identity[2]
                            try:
                                text = _content(path, identity, policy, deadline)
                                body = set(_terms(text))
                            except Exception:
                                # A malformed, encrypted, oversized or stale
                                # document is not evidence of a non-match.
                                skipped += 1
                                continue
                            if path.suffix.casefold() == ".pdf" and not body:
                                skipped += 1
                                continue
                        if any(t not in body for t in required):
                            continue
                        combined = path_tokens | body
                        if any(not (alternatives[t] & combined) for t in topic_terms):
                            continue
                        if file_identity(policy.check(path)) != identity:
                            continue
                        score, reasons = 0, []
                        for term in topic_terms:
                            if term in name_tokens:
                                score += 12
                            elif alternatives[term] & name_tokens:
                                score += 8
                            elif term in path_tokens:
                                score += 6
                            elif alternatives[term] & path_tokens:
                                score += 4
                            elif term in body:
                                score += 3
                            elif alternatives[term] & body:
                                score += 1
                        if topic_terms and any(alternatives[t] & path_tokens for t in topic_terms):
                            reasons.append("name/folder topic match")
                        if needs_content:
                            reasons.append("local document text match")
                        if kind != "file":
                            reasons.append(f"type {kind}")
                        if created_window:
                            reasons.append("created " + datetime.fromtimestamp(born).strftime("%Y-%m-%d %H:%M"))
                        if query.modified:
                            label = "in the past 7 days" if query.modified.casefold() in {"recently", "last week", "past week"} else query.modified
                            reasons.append(f"modified {label}")
                        if min_bytes:
                            reasons.append(f"at least {min_bytes / 1024**2:.1f} MiB")
                        hits.append(SearchHit(path, identity, modified, score, tuple(reasons)))
                    except (OSError, ValueError, RuntimeError):
                        continue
        except (OSError, ValueError):
            limited = True
    hits.sort(key=lambda hit: (-hit.score, -hit.modified, str(hit.path).casefold(), str(hit.path)))
    return SearchResults(tuple(hits[:MAX_RESULTS]), len(hits), scanned, skipped, limited, root, unknown_creation)
