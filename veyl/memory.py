"""Opt-in, bounded local file memory. No document text or prompts are stored."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
from time import monotonic, time
import unicodedata

from .path_policy import AccessPolicy, PathDenied, file_identity, safe_path
from .state import STATE_DIR

MEMORY_PATH = STATE_DIR / "memory.sqlite3"
MAX_RECENT = 20
MAX_ALIASES = 32
MAX_AGE = 30 * 24 * 60 * 60
MAX_DB_BYTES = 2 * 1024 * 1024
MAX_PATH_LENGTH = 4096
SCHEMA_VERSION = 1


def _label(value):
    value = unicodedata.normalize("NFC", value.strip())
    if (not re.fullmatch(r"[^\W_][\w .-]{0,63}", value)
            or value.casefold() in {"last file", "last output", "recent files", "all"}):
        raise PathDenied("Use a label of 1–64 letters, numbers, spaces, dots, dashes or underscores; avoid reserved labels.")
    return value


def _identity(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 6
            or any(type(part) is not int for part in value)
            or value[1] <= 0 or value[2] < 0):
        raise PathDenied("Invalid stored file identity.")
    return tuple(value)


class MemoryStore:
    def __init__(self, path=None, *, clock=time):
        self.path = Path(MEMORY_PATH if path is None else path)
        self.clock = clock
        self._disabled_signature = None
        self._disabled_until = 0.0

    @contextmanager
    def _connection(self, *, create=False, write=False):
        # Most users have memory disabled. No database is created and no
        # connection or schema work is needed for a missing store.
        if not create and not self.path.exists() and not self.path.is_symlink():
            yield None
            return
        path = safe_path(self.path)
        if create:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = safe_path(path)
            if not path.exists():
                try:
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(fd)
                except FileExistsError:
                    pass
                path = safe_path(path)
        if path.exists() and (not path.is_file() or path.stat().st_size > MAX_DB_BYTES):
            raise PathDenied("Memory database is invalid or exceeds its size limit.")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = safe_path(str(path) + suffix)
            if sidecar.exists() and (not sidecar.is_file() or sidecar.stat().st_size > MAX_DB_BYTES):
                raise PathDenied("Invalid memory database sidecar.")
        mode = "rwc" if create else "rw" if write else "ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=0.5)) as db:
            db.execute("PRAGMA trusted_schema = OFF")
            if write:
                # Retain no deleted row payloads in freelist pages. This is
                # not a guarantee of forensic erasure on the underlying disk.
                db.execute("PRAGMA secure_delete = ON")
                db.execute("BEGIN IMMEDIATE")
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0 and create:
                    # Do not adopt a pre-existing, unrelated database.
                    if db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone():
                        raise PathDenied("Unknown memory database format.")
                    db.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))")
                    db.execute("INSERT INTO settings VALUES (1,0)")
                    db.execute("""CREATE TABLE entries (
                        kind TEXT NOT NULL CHECK(kind IN ('alias','recent','output')),
                        key TEXT NOT NULL, label TEXT NOT NULL, path TEXT NOT NULL,
                        identity TEXT NOT NULL, seen REAL NOT NULL,
                        PRIMARY KEY(kind,key))""")
                    db.execute("CREATE INDEX entries_recent ON entries(kind,seen DESC,key)")
                    db.execute("PRAGMA user_version = 1")
                    version = SCHEMA_VERSION
                if version != SCHEMA_VERSION:
                    raise PathDenied("Unknown memory database version.")
                yield db
                if write:
                    db.commit()
            except BaseException:
                if write:
                    db.rollback()
                raise

    @staticmethod
    def _enabled(db):
        row = db.execute("SELECT enabled FROM settings WHERE id=1").fetchone()
        if row not in ((0,), (1,)):
            raise PathDenied("Invalid memory setting.")
        return row == (1,)

    def status(self):
        with self._connection() as db:
            if db is None or not self._enabled(db):
                return False, 0, 0
            cutoff = self.clock() - MAX_AGE
            aliases = db.execute("SELECT count(*) FROM entries WHERE kind='alias'").fetchone()[0]
            recent = db.execute("SELECT count(*) FROM entries WHERE kind='recent' AND seen>=?", (cutoff,)).fetchone()[0]
            return True, aliases, recent

    def enable(self):
        self._disabled_signature = None
        with self._connection(create=True, write=True) as db:
            db.execute("UPDATE settings SET enabled=1 WHERE id=1")
            if not self._enabled(db):
                raise PathDenied("Unable to enable memory.")

    def clear(self, *, disable=False):
        self._disabled_signature = None
        with self._connection(write=True) as db:
            if db is None:
                return
            db.execute("DELETE FROM entries")
            db.execute("DROP TABLE IF EXISTS tasks")
            if disable:
                db.execute("UPDATE settings SET enabled=0 WHERE id=1")

    def task(self, action, label="", report=None):
        """Persist only a desired layout. Never serialize a plan or approval."""
        from . import workflows as wf
        from .goals import FILE, literal, FolderGoal

        key = _label(label).casefold() if action != "list" else ""
        with self._connection(write=True) as db:
            if db is None or not self._enabled(db):
                raise PathDenied("Persistent memory is off. Type 'memory on' first.")
            db.execute("CREATE TABLE IF NOT EXISTS tasks (key TEXT PRIMARY KEY, folder TEXT, names TEXT)")
            if action == "list":
                labels = [_label(row[0]) for row in db.execute("SELECT key FROM tasks ORDER BY key LIMIT 32")]
                return "Saved tasks: " + (", ".join(labels) or "none")
            if action == "forget":
                deleted = db.execute("DELETE FROM tasks WHERE key=?", (key,)).rowcount
                return "Task forgotten." if deleted else "No matching task."
            if action == "remember":
                if not report or not report.layout or not report.check()[0]:
                    raise PathDenied("Complete and verify an 'ensure' folder goal first.")
                folder, names = report.layout
                if db.execute("SELECT 1 FROM tasks WHERE key=?", (key,)).fetchone():
                    raise PathDenied("Task already exists. Forget it before replacing it.")
                if db.execute("SELECT count(*) FROM tasks").fetchone()[0] >= MAX_ALIASES:
                    raise PathDenied("Forget an unused task first.")
                db.execute("INSERT INTO tasks VALUES (?,?,?)", (key, str(folder), json.dumps(names)))
                return f"Saved task {key} for {folder}. Recall with 'recall task {key}'."
            row = db.execute("SELECT folder,names FROM tasks WHERE key=?", (key,)).fetchone()
            if not row:
                raise PathDenied("No matching task.")
            folder, names = Path(row[0]), json.loads(row[1])
        policy = AccessPolicy.load()
        if (not folder.is_absolute() or folder.parent != policy.check(wf.DEFAULT_WORKSPACE)
                or policy.check(folder) != folder or not isinstance(names, list)
                or not 1 <= len(names) <= 6 or any(not FILE.fullmatch(f'"{literal(n)}"') for n in names)
                or len(set(n.casefold() for n in names)) != len(names)):
            raise PathDenied("Task is invalid or belongs to another workspace.")
        return FolderGoal(literal(folder.name), [(n, "ensure") for n in names],
                          monotonic() + wf.REVIEW_SECONDS, False)

    def _verified(self, path, identity, policy=None):
        policy = AccessPolicy.load() if policy is None else policy
        if (not isinstance(path, (str, Path)) or len(str(path)) > MAX_PATH_LENGTH
                or not Path(path).is_absolute()):
            raise PathDenied("Invalid remembered path.")
        original = Path(path)
        canonical = policy.check(original)
        if canonical != original or file_identity(canonical) != _identity(identity):
            raise PathDenied("Remembered file changed or is unavailable. Locate it again.")
        return canonical, _identity(identity)

    def _prune(self, db, now):
        db.execute("DELETE FROM entries WHERE kind IN ('recent','output') AND seen<?", (now-MAX_AGE,))
        db.execute("""DELETE FROM entries WHERE kind='recent' AND key NOT IN
                   (SELECT key FROM entries WHERE kind='recent' ORDER BY rowid DESC LIMIT ?)""", (MAX_RECENT,))

    def record(self, path, identity, *, output=False):
        """Record only a verified file observation when explicitly enabled."""
        # Check cheaply before opening a database for an opt-out user.
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return False
        signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        if self._disabled_signature == signature and monotonic() < self._disabled_until:
            return False
        with self._connection(write=True) as db:
            if db is None or not self._enabled(db):
                self._disabled_signature = signature
                self._disabled_until = monotonic() + 1.0
                return False
            self._disabled_signature = None
            path, identity = self._verified(path, identity)
            now = self.clock()
            value = str(path)
            # Native case semantics, not casefolding Linux paths.
            key = str(path).casefold() if os.name == "nt" else value
            payload = json.dumps(identity, separators=(",", ":"))
            db.execute("INSERT OR REPLACE INTO entries VALUES ('recent',?,'',?,?,?)", (key, value, payload, now))
            if output:
                db.execute("INSERT OR REPLACE INTO entries VALUES ('output','last','',?,?,?)", (value, payload, now))
            self._prune(db, now)
            return True

    def remember(self, label, path, identity):
        label = _label(label)
        with self._connection(write=True) as db:
            if db is None or not self._enabled(db):
                raise PathDenied("Persistent memory is off. Type 'memory on' first.")
            path, identity = self._verified(path, identity)
            key = label.casefold()
            if db.execute("SELECT 1 FROM entries WHERE kind='alias' AND key=?", (key,)).fetchone():
                raise PathDenied("That label already exists. Forget the label explicitly before replacing it.")
            if db.execute("SELECT count(*) FROM entries WHERE kind='alias'").fetchone()[0] >= MAX_ALIASES:
                raise PathDenied(f"Memory has reached its {MAX_ALIASES}-label limit. Forget an unused label.")
            db.execute("INSERT INTO entries VALUES ('alias',?,?,?,?,?)",
                       (key, label, str(path), json.dumps(identity, separators=(",", ":")), self.clock()))

    def forget(self, label):
        label = _label(label)
        with self._connection(write=True) as db:
            if db is None or not self._enabled(db):
                raise PathDenied("Persistent memory is off.")
            return db.execute("DELETE FROM entries WHERE kind='alias' AND key=?", (label.casefold(),)).rowcount == 1

    def _resolve_row(self, row, policy=None):
        if row is None:
            raise PathDenied("No matching memory. Locate the intended file.")
        try:
            path, raw = row
            if not isinstance(raw, str) or len(raw) > 512:
                raise PathDenied("Invalid remembered identity.")
            return self._verified(path, json.loads(raw), policy)
        except (OSError, ValueError, RuntimeError, TypeError):
            # Do not expose a previously allowed but now blocked path.
            raise PathDenied("Remembered file changed, expired, or is unavailable. Locate it again.") from None

    def recall(self, label):
        key = label.strip().casefold()
        with self._connection() as db:
            if db is None or not self._enabled(db):
                raise PathDenied("Persistent memory is off. Type 'memory on' first.")
            if key in {"last file", "last output"}:
                kind = "recent" if key == "last file" else "output"
                row = db.execute("SELECT path,identity FROM entries WHERE kind=? AND seen>=? ORDER BY rowid DESC LIMIT 1",
                                 (kind, self.clock()-MAX_AGE)).fetchone()
            else:
                row = db.execute("SELECT path,identity FROM entries WHERE kind='alias' AND key=?",
                                 (_label(label).casefold(),)).fetchone()
        # A stale latest observation never silently falls back to an older file.
        return self._resolve_row(row)

    def list_verified(self, *, recent=False):
        with self._connection() as db:
            if db is None or not self._enabled(db):
                raise PathDenied("Persistent memory is off. Type 'memory on' first.")
            if recent:
                rows = db.execute("SELECT label,path,identity FROM entries WHERE kind='recent' AND seen>=? ORDER BY rowid DESC LIMIT ?",
                                  (self.clock()-MAX_AGE, MAX_RECENT)).fetchall()
            else:
                rows = db.execute("SELECT label,path,identity FROM entries WHERE kind='alias' ORDER BY key LIMIT ?", (MAX_ALIASES,)).fetchall()
        policy = AccessPolicy.load()
        result, skipped = [], 0
        for label, path, raw in rows:
            try:
                if not recent:
                    label = _label(label)
                result.append((label, self._resolve_row((path, raw), policy)[0]))
            except (OSError, ValueError):
                skipped += 1
        return result, skipped


def clears_inference_cache(text):
    return " ".join(text.strip().casefold().split()) in {
        "memory off", "disable memory", "clear memory", "forget memory all",
        "forget all memory", "clear context", "forget context", "forget that"}


def handle_memory(context, text):
    """Direct commands only. The model cannot write or activate memory."""
    from .language import _unquote
    from .nlu import is_negated, outside_quotes
    from .resolver import resolve_unique
    from .path_policy import DEFAULT_WORKSPACE

    value = text.strip()
    command = " ".join(value.casefold().split())
    exact = {"memory on", "enable memory", "memory off", "disable memory",
             "memory status", "show memory", "show remembered files",
             "memory recent", "recent remembered files", "clear memory",
             "forget memory all", "forget all memory"}
    remember = re.match(r"^remember (.+)$", value, re.I)
    separators = list(re.finditer(r"(?<!\S)as(?=\s|$)", outside_quotes(remember[1]), re.I)) if remember else []
    recall = re.fullmatch(r"recall (.+)", value, re.I)
    forget = re.fullmatch(r"forget memory (.+)", value, re.I)
    task = re.fullmatch(r"(remember|recall|forget) task (.+)", value, re.I)
    if task or command == "list tasks":
        if any((context.workflow, context.language_dialogue, context.paused, context.file_choice,
                context.creation_type, context.workflow_rollback)):
            return "Finish or cancel the pending request first."
        try:
            if task and (is_negated(text) or re.search(r"\bthen\b", value, re.I)):
                return "Use a direct task command."
            result = (context.memory.task(task[1].casefold(), task[2], context.goal_report)
                      if task else context.memory.task("list"))
            return result if isinstance(result, str) else result.review(context)
        except (OSError, ValueError, RuntimeError, TypeError, sqlite3.Error) as exc:
            return f"Task request refused: {exc}"
    if command not in exact and not separators and not recall and not forget:
        return None
    context.file_choice = context.language_dialogue = context.workflow = None
    store = context.memory
    if (is_negated(text) or any(ord(c) < 32 for c in text) or len(text) > MAX_PATH_LENGTH + 100
            or re.search(r"\b(?:then|after that)\b|[;`|&<>]", outside_quotes(text), re.I)):
        return "Memory request refused. Use a direct command."
    try:
        if command in {"memory on", "enable memory"}:
            store.enable()
            context.memory_warning = None
            return "Persistent memory enabled. Verified file paths and metadata are stored locally from now on. No document contents or prompts are saved. Use 'memory off' to remove saved entries and disable tracking."
        if command in {"memory off", "disable memory", "clear memory", "forget memory all", "forget all memory"}:
            disable = command in {"memory off", "disable memory"}
            store.clear(disable=disable)
            context.clear()
            context.transfer_preference = context.goal_report = None
            context.recent_files.clear()
            context.current_output = None
            context.memory_warning = None
            return ("Persistent memory disabled; saved entries and active file context cleared." if disable
                    else "Saved memory entries and active file context cleared. Memory setting unchanged.")
        if command == "memory status":
            enabled, aliases, recent = store.status()
            return (f"Persistent memory: {'on' if enabled else 'off'}. {aliases} saved labels; {recent} recent entries."
                    + (" Last automatic memory write failed; use 'memory status' after fixing the store." if context.memory_warning else ""))
        if command in {"show memory", "show remembered files", "memory recent", "recent remembered files"}:
            recent = command in {"memory recent", "recent remembered files"}
            rows, skipped = store.list_verified(recent=recent)
            lines = [f"{label}: {path}" if label else str(path) for label, path in rows]
            if not lines:
                lines = ["No verified remembered files."]
            if skipped:
                lines.append(f"{skipped} stale or inaccessible entry/entries hidden.")
            return "\n".join(lines)
        if forget:
            return "Memory label removed." if store.forget(_unquote(forget[1])) else "No matching memory label."
        if recall:
            # Never leave an earlier active file selected on a failed recall.
            context.clear()
            path, identity = store.recall(_unquote(recall[1]))
            # Same bounded metadata-verified selection used by discovery.
            # No document read, full-file hashing, or LLM call is required.
            context.selection = ((path, identity),)
            context.selection_notice = ""
            return f"Recalled: {path}. You can now refer to it as 'it'. Normal action confirmation still applies."
        if len(separators) != 1:
            raise PathDenied("Say 'remember it as LABEL' or quote a filename containing 'as'.")
        sep = separators[0]
        token = remember[1][:sep.start()].strip()
        label = _label(_unquote(remember[1][sep.end():].strip()))
        source = _unquote(token)
        enabled, _, _ = store.status()
        if not enabled:
            raise PathDenied("Persistent memory is off. Type 'memory on' first.")
        policy = AccessPolicy.load()
        if token == source and source.casefold() in {"it", "that file", "this file"}:
            path = context.resolve()
        else:
            path = resolve_unique(source, policy, DEFAULT_WORKSPACE)
        identity = file_identity(policy.check(path))
        store.remember(label, path, identity)
        return f"Remembered {label}: {path}. Recall it with 'recall {label}'."
    except (OSError, ValueError, RuntimeError, TypeError, sqlite3.Error) as exc:
        return f"Memory request refused: {exc}"
