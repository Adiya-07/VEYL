"""
executor.py — Takes a proposed tool call, sends it through the permission
layer, executes it if approved, and logs every action (approved or not)
for the history/undo view.
"""

import json
from datetime import datetime
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from .tools import TOOL_REGISTRY
from .undo import capture_before, record_success
from .path_policy import (AccessPolicy, PathDenied, prepare_paths, safe_path,
                          file_identity, path_witness, directory_witness, operation_directories)
from .state import STATE_DIR
from .validation import ArgumentValidationError, validate_arguments
from .permissions import confirm, PermissionDenied, RiskTier, describe_plan

LOG_PATH = STATE_DIR / "history.jsonl"
_TOOL_LOCK = Lock()
# Trusted workflow preconditions, scoped to one executor invocation.
workflow_guard = ContextVar("workflow_guard", default=None)
_PATH_OUTPUT_TOOLS = {"create_folder", "create_file", "move_file", "copy_file",
                      "rename_file", "pdf_create", "pdf_rotate", "pdf_remove",
                      "pdf_extract", "pdf_insert"}


def _check_workflow():
    guard = workflow_guard.get()
    if guard is not None:
        guard()



def _log(entry: dict) -> None:
    try:
        path = safe_path(LOG_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        with safe_path(path).open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except (OSError, ValueError) as exc:
        print(f"Warning: action history could not be written: {exc}")


def execute_tool_call(name: str, args: object, *, request_user=None) -> dict:
    """Shared entry point for trusted CLI and future GUI callers.

    An optional trusted frontend callback collects approval text. Only one
    registered tool call may run at a time in this process, including its
    confirmation. A busy or reentrant call fails without executing.
    """
    if not _TOOL_LOCK.acquire(blocking=False):
        return {"error": "VEYL is busy with another tool call. Try again after it finishes."}
    try:
        return _execute_tool_call(name, args, request_user)
    finally:
        _TOOL_LOCK.release()


def _execute_tool_call(name, args, request_user):
    """Validate, authorize, execute and record a single registered action."""
    if not isinstance(name, str) or name not in TOOL_REGISTRY:
        return {"error": f"Unknown tool '{name}' — refusing to execute."}

    entry = TOOL_REGISTRY[name]
    try:
        args = validate_arguments(name, args, entry["input_schema"])
    except ArgumentValidationError as e:
        _log({
            "timestamp": datetime.now().isoformat(),
            "action": name,
            "status": "invalid_arguments",
            "error": str(e),
        })
        return {"error": f"Invalid arguments for {name}: {e}"}

    tier = entry["tier"]
    source = None
    identity = None
    directories = ()
    approved_directories = None
    try:
        args = prepare_paths(name, args, AccessPolicy.load())
        _check_workflow()
        if tier in {RiskTier.REVERSIBLE_WRITE, RiskTier.DESTRUCTIVE}:
            directories = operation_directories(name, args)
            approved_directories = directory_witness(*directories)
            source = args.get("source") or (args["path"] if name == "delete_file" else None)
            if source is not None:
                identity = file_identity(source)
    except (PathDenied, OSError) as e:
        _log({"timestamp": datetime.now().isoformat(), "action": name,
              "status": "blocked_path", "reason": str(e)})
        return {"error": f"Path blocked: {e}"}

    plan_desc = describe_plan(name, args)

    try:
        if tier == RiskTier.BLOCKED:
            raise PermissionDenied(f"Action '{name}' is blocked by policy.")
        if request_user is None:
            approved = confirm(name, args, tier)
        else:
            approved = confirm(name, args, tier, request_user=request_user)
    except PermissionDenied as e:
        _log({
            "timestamp": datetime.now().isoformat(),
            "action": plan_desc,
            "status": "blocked",
            "reason": str(e),
        })
        return {"error": str(e)}

    except (EOFError, KeyboardInterrupt):
        raise
    except Exception as e:
        _log({"timestamp": datetime.now().isoformat(), "action": plan_desc,
              "status": "confirmation_error", "reason": str(e)})
        return {"error": "Confirmation unavailable. No action taken."}

    if approved is not True:
        _log({
            "timestamp": datetime.now().isoformat(),
            "action": plan_desc,
            "status": "declined_by_user",
        })
        return {"error": "User declined this action."}

    try:
        # Recheck after waiting for user confirmation.
        args = prepare_paths(name, args, AccessPolicy.load())
        _check_workflow()
        if source is not None and file_identity(source) != identity:
            raise PathDenied("Source changed after approval; select it again.")
        if approved_directories is not None and directory_witness(*directories) != approved_directories:
            raise PathDenied("Approved folder changed after approval; request the action again.")
        snapshot = capture_before(name, args)
        # Undo fingerprinting may take time; check again before dispatch.
        if approved_directories is not None:
            args = prepare_paths(name, args, AccessPolicy.load())
            _check_workflow()
            if source is not None and file_identity(source) != identity:
                raise PathDenied("Source changed after approval; select it again.")
            if directory_witness(*directories) != approved_directories:
                raise PathDenied("Approved folder changed before execution; request the action again.")
        result = entry["fn"](**args)
        structured = {"output_path": result} if name in _PATH_OUTPUT_TOOLS and isinstance(result, str) else {}
        if workflow_guard.get() is not None and structured:
            try:
                witness = path_witness(result, AccessPolicy.load())
                expected_kind = "folder" if name == "create_folder" else "file"
                if witness[0] != expected_kind:
                    raise PathDenied("Expected output is unavailable.")
                structured["output_witness"] = witness
            except (OSError, ValueError):
                # Finish normal history/undo handling even if the workflow
                # cannot safely use the output. The caller will stop.
                pass
        undo_id = None
        undo_warning = None
        if snapshot is not None:
            try:
                undo_id = record_success(name, snapshot, result)
            except (OSError, ValueError, RuntimeError, TypeError) as exc:
                undo_warning = f"Action succeeded, but undo is unavailable: {exc}"
        _log({
            "timestamp": datetime.now().isoformat(),
            "action": plan_desc,
            "status": "executed",
            "result": str(result),
            "undo_id": undo_id,
            "undo_warning": undo_warning,
        })
        if undo_id:
            return {"result": f"{result}\nUndo ID: {undo_id}", "undo_id": undo_id, **structured}
        if undo_warning:
            return {"result": f"{result}\n{undo_warning}", **structured}
        return {"result": result, **structured}
    except Exception as e:
        _log({
            "timestamp": datetime.now().isoformat(),
            "action": plan_desc,
            "status": "error",
            "error": str(e),
        })
        return {"error": f"Execution failed: {e}"}


def print_history(limit: int = 20) -> None:
    """Print the most recent N logged actions."""
    if not LOG_PATH.exists():
        print("No history yet.")
        return
    try:
        lines = safe_path(LOG_PATH).read_text(encoding="utf-8").strip().splitlines()[-limit:]
    except (OSError, ValueError) as exc:
        print(f"History unavailable: {exc}")
        return
    for line in lines:
        try:
            entry = json.loads(line)
            print(f"[{entry['timestamp']}] {entry['status']:>16} — {entry['action']}")
        except (ValueError, TypeError, KeyError):
            print("Skipped invalid history entry.")
