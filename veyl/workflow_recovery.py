"""Local write-ahead workflow journal and explicitly reviewed reverse execution."""
from contextlib import contextmanager
from datetime import datetime, timezone
import heapq
import json
import os
from pathlib import Path
import re
import stat
from time import monotonic, time_ns
import uuid

from . import undo
from .executor import _TOOL_LOCK
from .path_policy import AccessPolicy, PathDenied, path_witness, safe_path
from .recovery import recoverable_delete
from .state import STATE_DIR

JOURNAL_ROOT = STATE_DIR / "workflows"
MAX_STEPS = 12
MAX_RECORD_BYTES = 128 * 1024
HISTORY_LIMIT = 20
REVIEW_SECONDS = 180
READ_ONLY = {"locate", "list_directory", "pdf_page_count"}
CREATED = {"create_zip", "create_file", "create_folder", "pdf_create", "pdf_rotate", "pdf_extract"}
MUTATIONS = CREATED | undo.SUPPORTED
ID = re.compile(r"[0-9a-f]{32}")


def _path(journal_id, create=False):
    if not isinstance(journal_id, str) or not ID.fullmatch(journal_id):
        raise PathDenied("Use the ID from 'workflow history'.")
    root = safe_path(JOURNAL_ROOT)
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return safe_path(root / (journal_id + ".json"))


def _save(data):
    if len(json.dumps(data).encode("utf-8")) > MAX_RECORD_BYTES:
        raise PathDenied("Workflow journal exceeds its storage limit.")
    undo._save(_path(data["id"], create=True), data)


def _load(journal_id):
    with _path(journal_id).open("rb") as stream:
        raw = stream.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise PathDenied("Workflow journal is too large.")
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get("version") != 1
            or data.get("id") != journal_id
            or data.get("state") not in {"running", "completed", "stopped", "uncertain",
                                         "rolling_back", "blocked", "rolled_back"}
            or not isinstance(data.get("steps"), list) or not 1 <= len(data["steps"]) <= MAX_STEPS
            or not isinstance(data.get("restored"), dict)
            or not isinstance(data.get("created_at"), str)):
        raise PathDenied("Invalid workflow journal.")
    for step in data["steps"]:
        if (not isinstance(step, dict) or step.get("action") not in READ_ONLY | MUTATIONS
                or step.get("state") not in {"planned", "pending", "done", "reversed"}
                or not isinstance(step.get("description"), str)):
            raise PathDenied("Invalid workflow step.")
        if step["state"] in {"done", "reversed"} and step["action"] in MUTATIONS:
            if not isinstance(step.get("output"), str):
                raise PathDenied("Invalid workflow output.")
            if step["action"] == "create_folder":
                if (step.get("kind") != "folder" or not isinstance(step.get("identity"), list)
                        or len(step["identity"]) != 2
                        or not all(type(x) is int for x in step["identity"])):
                    raise PathDenied("Invalid folder identity.")
            elif step.get("kind") != "file" or not _valid_fingerprint(step.get("fingerprint")):
                raise PathDenied("Invalid file identity.")
            if step["action"] in undo.SUPPORTED:
                record = step.get("undo")
                if (not isinstance(record, dict) or record.get("action") != step["action"]
                        or record.get("destination") != step["output"]
                        or record.get("fingerprint") != step["fingerprint"]
                        or not isinstance(record.get("id"), str) or not ID.fullmatch(record["id"])
                        or not isinstance(record.get("source"), str)
                        or not _valid_fingerprint(record.get("source_fingerprint"))):
                    raise PathDenied("Invalid linked undo record.")
    if (len(data["restored"]) > MAX_STEPS
            or not all(_valid_fingerprint(value) for value in data["restored"].values())):
        raise PathDenied("Invalid restored-file identities.")
    return data


def _valid_fingerprint(value):
    return (isinstance(value, dict) and isinstance(value.get("identity"), list)
            and len(value["identity"]) == 6 and all(type(x) is int for x in value["identity"])
            and isinstance(value.get("sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None)


def history():
    root = safe_path(JOURNAL_ROOT)
    if not root.exists():
        return []
    # Read only the newest bounded set of records, not every JSON document.
    candidates = heapq.nlargest(HISTORY_LIMIT, (
        p.name for p in root.iterdir() if ID.fullmatch(p.stem) and p.suffix == ".json"))
    records = []
    for name in candidates:
        try:
            records.append(_load(Path(name).stem))
        except (OSError, ValueError, TypeError):
            # A damaged newest journal must never silently select an older
            # workflow when the user asks for the last one.
            records.append({"id": Path(name).stem, "state": "unreadable", "steps": []})
    return records


def _raw_identity(path):
    info = safe_path(path).stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
        raise PathDenied("Expected an identifiable regular file.")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, stat.S_IMODE(info.st_mode)]


def _stable(fingerprint):
    identity = fingerprint["identity"]
    return (identity[:4], identity[5], fingerprint["sha256"])


class Journal:
    def __init__(self, steps):
        self.stop_saved = False
        self.data = {
            "version": 1, "id": f"{time_ns():016x}{uuid.uuid4().hex[:16]}",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "state": "running", "restored": {},
            "steps": [{"action": step.action, "description": step.describe(),
                       "state": "planned"} for step in steps],
        }
        _save(self.data)

    @property
    def id(self):
        return self.data["id"]

    def before(self, index):
        self.data["steps"][index]["state"] = "pending"
        _save(self.data)

    def verified(self, index, step, context, witness, outcome):
        entry = self.data["steps"][index]
        if step.action in MUTATIONS:
            entry["output"] = str(step.output)
            entry["kind"] = witness.kind
            if witness.kind == "folder":
                entry["identity"] = list(witness.identity)
            else:
                fingerprint = context.fingerprint
                if (context.path != step.output or not fingerprint
                        or _raw_identity(step.output) != fingerprint["identity"]):
                    raise PathDenied("Verified output has no trustworthy recovery fingerprint.")
                # Session already hashed it; do not hash again to journal it.
                entry["fingerprint"] = fingerprint
                if step.action in undo.SUPPORTED:
                    data = undo._load(outcome["undo_id"])
                    if (data["state"] != "ready" or data["action"] != step.action
                            or data["destination"] != entry["output"]
                            or data["source"] != step.args["source"]
                            or data["fingerprint"] != fingerprint):
                        raise PathDenied("Unexpected individual undo record.")
                    entry["undo"] = data
        entry["state"] = "done"
        _save(self.data)

    def stop(self, index, *, declined=False):
        entry = self.data["steps"][index]
        if declined and entry["state"] == "pending":
            entry["state"] = "planned"
        self.data["state"] = "uncertain" if entry["state"] == "pending" else "stopped"
        _save(self.data)
        self.stop_saved = True

    def finish(self):
        self.data["state"] = "completed"
        _save(self.data)


def _verified_file(path, original, restored):
    expected = restored.get(str(path), original)
    if _stable(expected) != _stable(original):
        raise PathDenied("Restored file does not match its earlier workflow identity.")
    # Reject metadata drift before reading large files.
    if _raw_identity(path) != expected["identity"]:
        raise PathDenied(f"File changed since workflow: {path}")
    if undo._fingerprint(path) != expected:
        raise PathDenied(f"File contents changed since workflow: {path}")
    return expected


def _prepare(entry, restored):
    policy = AccessPolicy.load()
    action = entry["action"]
    dest = policy.check(entry["output"], write=True)
    if action == "create_folder":
        if path_witness(dest, policy) != ("folder", tuple(entry["identity"])):
            raise PathDenied(f"Created folder changed: {dest}")
        if next(dest.iterdir(), None) is not None:
            raise PathDenied(f"Created folder is not empty: {dest}")
        return dest, None, None
    fingerprint = _verified_file(dest, entry["fingerprint"], restored)
    source = None
    if action in undo.SUPPORTED:
        record = entry["undo"]
        if (record["action"] != action or record["destination"] != str(dest)
                or record["fingerprint"] != entry["fingerprint"]
                or undo._load(record["id"]) != record or record["state"] != "ready"):
            raise PathDenied("Individual undo record changed or is no longer available.")
        source = policy.check(record["source"], write=action != "copy_file")
        if source == dest:
            raise PathDenied("Original and output paths coincide.")
        if action == "copy_file":
            _verified_file(source, record["source_fingerprint"], restored)
        else:
            if path_witness(source, policy)[0] != "missing" or not source.parent.is_dir():
                raise PathDenied(f"Original location occupied or missing parent: {source}")
            if dest.stat().st_dev != source.parent.stat().st_dev:
                raise PathDenied("Cross-volume rollback is not supported.")
    return dest, source, fingerprint


def _reverse(entry, restored, prepared):
    dest, source, fingerprint = prepared
    action = entry["action"]
    # Recheck path policy and quick identity immediately before touching disk.
    policy = AccessPolicy.load()
    if policy.check(dest, write=True) != dest:
        raise PathDenied("Output location changed.")
    if action == "create_folder":
        if path_witness(dest, policy) != ("folder", tuple(entry["identity"])):
            raise PathDenied("Folder changed after validation.")
        dest.rmdir()  # Never recursive; refuses any new user files.
        result = f"Removed empty folder {dest}."
    else:
        if _raw_identity(dest) != fingerprint["identity"]:
            raise PathDenied("Output changed after validation.")
        if action in {"move_file", "rename_file"}:
            source = policy.check(source, write=True)
            if path_witness(source, policy)[0] != "missing":
                raise PathDenied("Original path is occupied.")
            if os.name == "nt":
                os.rename(dest, source)
            else:
                os.link(dest, source)
                dest.unlink()
            fresh = undo._fingerprint(source)
            if _stable(fresh) != _stable(fingerprint):
                raise PathDenied("Restored file changed during rollback.")
            # A rename may change ctime. Only rebase the exact file restored
            # by our own verified reversal, never an arbitrarily changed file.
            restored[str(source)] = fresh
            result = f"Restored {source}."
        else:
            if source is not None:
                policy.check(source)
                original = entry["undo"]["source_fingerprint"]
                expected = restored.get(str(source), original)
                if _raw_identity(source) != expected["identity"]:
                    raise PathDenied("Original copy changed after validation.")
            def guard(path):
                if path != dest or _raw_identity(path) != fingerprint["identity"]:
                    raise PathDenied("Output changed before recovery.")
                if source is not None and _raw_identity(source) != expected["identity"]:
                    raise PathDenied("Original copy changed before recovery.")
            result = recoverable_delete(str(dest), before_move=guard)
    restored.pop(str(dest), None)
    return result


@contextmanager
def _claim(journal_id):
    # Exclude concurrent rollback of this record across VEYL processes.
    lock = safe_path(_path(journal_id).with_suffix(".lock"))
    with lock.open("x", encoding="utf-8"):
        pass
    try:
        yield
    finally:
        lock.unlink()


def _remaining(data):
    if (data["state"] not in {"completed", "stopped", "blocked"}
            or any(s["state"] == "pending" for s in data["steps"])):
        raise PathDenied("Workflow is interrupted, uncertain, or no longer eligible. Inspect its files and individual history; no automatic rollback.")
    return [s for s in reversed(data["steps"])
            if s["state"] == "done" and s["action"] in MUTATIONS]


def _preview(data):
    remaining = _remaining(data)
    if not remaining:
        return "No verified changes to roll back."
    lines = [f"Review rollback for workflow {data['id']}. No changes made."]
    for index, entry in enumerate(remaining, 1):
        action = entry["action"]
        dest = entry["output"]
        if action in {"move_file", "rename_file"}:
            effect = f"Move {dest} back to {entry['undo']['source']}"
        elif action == "create_folder":
            effect = f"Remove empty folder {dest}"
        else:
            effect = f"Move {dest} to recovery (retention applies)"
        lines.append(f"{index}. {effect}")
    lines.append("Type 'confirm rollback' within three minutes, or 'cancel'. "
                 "Each reversal is revalidated; a conflict stops rollback, so it may be partial.")
    return "\n".join(lines)


def _rollback(data):
    remaining = _remaining(data)
    if not _TOOL_LOCK.acquire(blocking=False):
        return "VEYL is busy. Request rollback again later."
    try:
        with _claim(data["id"]):
            if _load(data["id"]) != data:
                raise PathDenied("Workflow journal changed. Review it again.")
            results = []
            for entry in remaining:
                try:
                    prepared = _prepare(entry, data["restored"])
                except (OSError, ValueError, RuntimeError, TypeError) as exc:
                    data["state"] = "blocked"
                    _save(data)
                    return "\n".join([f"Rollback stopped: {exc}", *results,
                                      "No older steps reversed. Resolve the conflict and review again."])
                # Persist intention before any side effect, including updates
                # to the individual undo records.
                data["state"] = "rolling_back"
                entry["state"] = "pending"
                _save(data)
                record = entry.get("undo")
                try:
                    if record:
                        if undo._load(record["id"]) != record:
                            raise PathDenied("Individual undo record changed.")
                        undo._save(undo._record_path(record["id"]), dict(record, state="pending"))
                    detail = _reverse(entry, data["restored"], prepared)
                    if record:
                        undo._save(undo._record_path(record["id"]), dict(record, state="done"))
                    entry["state"] = "reversed"
                    _save(data)
                    results.append(detail)
                except (Exception, KeyboardInterrupt, EOFError) as exc:
                    data["state"] = "uncertain"
                    _save(data)
                    return "\n".join([f"Rollback interrupted: {exc}", *results,
                                      "Inspect the interrupted step before taking further action."])
            data["state"] = "rolled_back"
            _save(data)
            return "\n".join([f"Workflow rolled back: {len(results)} change(s) reversed.", *results])
    finally:
        _TOOL_LOCK.release()


def journal_message(journal):
    if journal is None:
        return ""
    return f"\nWorkflow ID: {journal.id}\nUse 'workflow history' or 'rollback workflow {journal.id}' to review recovery."


def handle_workflow_recovery(context, text):
    command = " ".join(text.casefold().split()).rstrip(".!")
    pending = context.workflow_rollback
    context.workflow_rollback = None
    try:
        if pending is not None:
            data, expires = pending
            if command in {"cancel", "stop", "no", "never mind", "nevermind"}:
                return "Rollback cancelled. No changes made."
            if command == "confirm rollback":
                if monotonic() > expires:
                    return "Rollback review expired. Request it again."
                context.clear()
                context.workflow_running = True
                try:
                    return _rollback(data)
                finally:
                    context.workflow_running = False
            if command in {"yes", "y", "ok", "okay"}:
                if monotonic() > expires:
                    return "Rollback review expired. Request it again."
                context.workflow_rollback = pending
                return _preview(data)
        if command in {"workflow history", "show workflow history", "list workflows"}:
            records = history()
            if not records:
                return "No workflow history."
            return "\n".join(f"{d['id']} | {d['state']} | "
                             f"{sum(s['state'] in {'done', 'reversed'} for s in d['steps'])}/{len(d['steps'])} verified"
                             for d in records)
        if command in {"rollback last workflow", "undo last workflow", "undo the last workflow"}:
            records = history()
            if not records:
                return "No workflow history."
            data = _load(records[0]["id"])
        elif command.startswith(("rollback workflow ", "undo workflow ")):
            data = _load(command.split(maxsplit=2)[2])
        elif command == "confirm rollback":
            return "No rollback awaiting confirmation. Request a rollback review first."
        else:
            return None
        preview = _preview(data)
        if _remaining(data):
            context.clear()
            context.workflow_rollback = (data, monotonic() + REVIEW_SECONDS)
        return preview
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError) as exc:
        return f"Workflow recovery refused: {exc}"
