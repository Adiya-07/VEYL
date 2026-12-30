"""
main.py — VEYL CLI entry point, running on a free local Ollama model.

Run with: python -m veyl.main
Requires Ollama installed and running locally, with a tool-capable model
pulled (see veyl/ollama_planner.py for setup instructions).

VEYL provides local file, conversion, editing and allowlisted app commands.
Operations use the permission/confirmation layer; raw shell execution is not supported.
"""

import sys
from time import perf_counter, monotonic
from .apps import AppController
from .permissions import interactive_files, routine_files_enabled
from .window_session import WindowSession
from .ollama_planner import OllamaPlanner
from .executor import execute_tool_call, print_history
from .permission_commands import handle_permission
from .recovery import handle_recovery, cleanup_expired
from .undo import handle_undo
from .language import normalize_read_command
from .nlu import is_negated
from .session import SessionContext, is_context_clear
from .memory import clears_inference_cache
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied


BANNER = r"""
 __     __ _____ __   __ _
 \ \   / /| ____|\ \ / /| |
  \ \ / / |  _|   \ V / | |
   \ V /  | |___   | |  | |___
    \_/   |_____|  |_|  |_____|

VEYL — Phase 4.4 (local desktop assistant) — running locally via Ollama
Type 'help' for commands and examples, 'history' for actions, or 'quit' to exit.
"""


def choose_pdf_save(source):
    print(f"Editing {source}")
    choice = input("Save a copy [Enter], replace original [r], or cancel [c]? ").strip().lower()
    return {"": "copy", "r": "replace"}.get(choice)


@interactive_files
def main():
    print(BANNER)
    if routine_files_enabled():
        print("Routine file changes run immediately in allowed folders. Edits save copies. "
              "Deletion and permission changes still require confirmation.")
    cleanup_expired(show=print)
    last_cleanup = monotonic()
    try:
        policy = AccessPolicy.load()
        if policy.visible(DEFAULT_WORKSPACE) and not DEFAULT_WORKSPACE.exists():
            policy.check(DEFAULT_WORKSPACE, write=True).mkdir(exist_ok=True)
    except (PathDenied, OSError) as exc:
        print(f"Workspace unavailable: {exc}")
    print(f"Type 'permissions' to view access rules. Default workspace: {DEFAULT_WORKSPACE}")
    try:
        planner = OllamaPlanner()
    except Exception as e:
        print(f"Couldn't connect to Ollama: {e}")
        print("Make sure Ollama is installed and running: https://ollama.com/download")
        sys.exit(1)

    print(f"AI model: {planner.model} | Fast path enabled")
    print("Type recycle bin to list deleted files; restore <ID> to recover one.")
    print("Type undo list to see reversible file operations; undo <ID> to reverse one.")
    print("Workflow recovery: workflow history, rollback last workflow.")
    print("Performance: performance status, performance reset, warm up model.")
    print("Screen reader (Windows, optional OCR): screen status, read screen, find Save as on screen, read window Notepad, screen performance.")
    print("Windows accessibility: controls status, list controls in window Notepad, find button Save in window Notepad.")
    print("Optional persistent file memory: memory on, memory status, recall last output.")
    context = SessionContext()
    apps = AppController()
    window_session = WindowSession()
    def read_command(command):
        if command == 'history':
            print_history()
        else:
            handle_permission(command) or handle_recovery(command) or handle_undo(command)


    def route(text):
        from .router import route_request
        return route_request(text, planner=planner, context=context, apps=apps,
                             window_session=window_session, read_command=read_command,
                             choose_save=None if routine_files_enabled() else choose_pdf_save)

    while True:
        try:
            user_input = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye.")
            sys.exit(0)

        if monotonic() - last_cleanup >= 3600:
            cleanup_expired(show=print)
            last_cleanup = monotonic()

        if not user_input:
            continue
        user_input = normalize_read_command(user_input)
        if user_input.lower() in ("quit", "exit"):
            print("bye.")
            break
        if user_input.lower() == "history":
            context.workflow = None
            context.workflow_rollback = None
            context.file_choice = None
            context.creation_type = None
            context.language_dialogue = None
            print_history()
            continue

        if handle_permission(user_input):
            context.clear()
            window_session.clear()
            continue

        if handle_recovery(user_input):
            context.workflow = None
            context.workflow_rollback = None
            context.file_choice = None
            context.creation_type = None
            context.language_dialogue = None
            if user_input.lower() not in {'recycle bin', 'recovery', 'list recovery'}:
                context.clear()
                window_session.clear()
            continue

        if is_context_clear(user_input) or clears_inference_cache(user_input):
            planner.clear_understanding_cache()
        if is_context_clear(user_input):
            window_session.clear()
            apps.forget()
        try:
            contextual = context.handle(user_input)
        except (KeyboardInterrupt, EOFError):
            context.clear()
            window_session.clear()
            print("\nAction cancelled.")
            continue
        if contextual is not None:
            print(context.with_suggestions(contextual))
            continue

        if handle_undo(user_input):
            if user_input.lower() != 'undo list':
                context.clear()
                window_session.clear()
            continue

        started = perf_counter()
        if is_negated(user_input):
            context.clear()
            window_session.clear()
            apps.forget()
            print('No action taken. Please clarify your request.')
            continue
        try:
            fast_result = route(user_input)
        except (KeyboardInterrupt, EOFError):
            context.clear()
            window_session.clear()
            print("\nAction cancelled.")
            continue
        except Exception as exc:
            context.clear()
            window_session.clear()
            print(f"\nRequest refused: {exc}")
            continue
        print(f"\nveyl> {context.with_suggestions(fast_result)}")
        print(f"[{perf_counter() - started:.2f}s elapsed, including confirmation]")


if __name__ == "__main__":
    main()
