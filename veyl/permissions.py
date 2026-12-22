"""
permissions.py — The permission / safety layer for VEYL.

Every tool the AI can call is tagged with a risk tier. This module decides
whether an action can run automatically, needs a one-click confirmation,
needs an explicit typed confirmation, or is blocked outright.

This is the part of VEYL that should never be bypassed — the LLM never
executes anything directly, it only ever *proposes* a call to a tool
function, and this layer decides what happens next.
"""

from dataclasses import dataclass
from enum import Enum


class RiskTier(Enum):
    READ_ONLY = "read_only"          # e.g. search, list, read — auto-run
    SENSITIVE_READ = "sensitive_read"  # screen pixels — fresh explicit consent
    REVERSIBLE_WRITE = "reversible"  # e.g. move, copy, rename, create folder — confirm
    DESTRUCTIVE = "destructive"      # e.g. delete, overwrite — explicit typed confirm
    BLOCKED = "blocked"              # e.g. raw shell exec, system file edits — never allowed


class PermissionDenied(Exception):
    pass


def describe_plan(action_name: str, args: dict) -> str:
    """Turn a proposed tool call into a plain-language description for the user."""
    arg_str = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return f"{action_name}({arg_str})"


@dataclass(frozen=True)
class ConfirmationRequest:
    """Immutable display data for a trusted terminal or GUI adapter."""
    action: str
    tier: RiskTier
    plan: str
    warning: str
    prompt: str


def _terminal_response(request):
    if request.tier == RiskTier.DESTRUCTIVE:
        print(f"\nWARNING: DESTRUCTIVE ACTION: {request.plan}")
        print(request.warning)
    else:
        print(f"\nVEYL wants to: {request.plan}")
        if request.warning:
            print(request.warning)
    return input(request.prompt)


def confirm(action_name: str, args: dict, tier: RiskTier, *, request_user=None) -> bool:
    """Central approval rules. An optional trusted UI collects the user's text.

    The UI is not allowed to select the risk tier or approve blocked tools.
    Closing a dialog (None), a non-string response, or an incorrect token
    refuses the action. The callback must not be supplied by the model.
    """
    plan = describe_plan(action_name, args)
    if tier == RiskTier.BLOCKED:
        raise PermissionDenied(
            f"Action '{action_name}' is blocked by policy and cannot be executed: {plan}"
        )
    if tier == RiskTier.READ_ONLY:
        if request_user is None:
            print(f"[auto] {plan}")
        return True
    if tier == RiskTier.REVERSIBLE_WRITE:
        request = ConfirmationRequest(action_name, tier, plan, "", "Proceed? [y/N]: ")
    elif tier == RiskTier.SENSITIVE_READ:
        if action_name == "inspect_controls":
            request = ConfirmationRequest(
                action_name, tier, plan,
                "Control labels may reveal private visible text. Approve only for the intended window. "
                "The accessibility result will be displayed in this session.",
                "Inspect once? [y/N]: ")
        else:
            request = ConfirmationRequest(
                action_name, tier, plan,
                "This may reveal private visible text. Approve only when the intended content is on screen. "
                "The OCR result will be displayed in this session.",
                "Capture once? [y/N]: ")
    elif tier == RiskTier.DESTRUCTIVE:
        warning = ("This moves the file to the recycle bin. Unpinned files expire automatically; restore is user-controlled."
                   if action_name == "delete_file" else "This cannot be easily undone.")
        request = ConfirmationRequest(
            action_name, tier, plan, warning,
            f"Type the action name '{action_name}' to confirm, or anything else to cancel: ")
    else:
        return False
    respond = _terminal_response if request_user is None else request_user
    response = respond(request)
    if type(response) is not str:
        return False
    if tier in {RiskTier.REVERSIBLE_WRITE, RiskTier.SENSITIVE_READ}:
        return response.strip().lower() == "y"
    return response.strip() == action_name
