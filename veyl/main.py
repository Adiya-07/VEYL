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
from .fast_path import run_fast_command
from .conversion_commands import run_conversion_command
from .image_commands import run_image_command
from .media_commands import run_media_command
from .archive_commands import run_archive_command
from .apps import AppController
from .app_commands import run_app_command
from .window_session import WindowSession
from .pdf_commands import run_pdf_command
from .ollama_planner import OllamaPlanner
from .executor import execute_tool_call, print_history
from .permission_commands import handle_permission
from .recovery import handle_recovery, cleanup_expired
from .undo import handle_undo
from .language import normalize_read_command, run_file_intent
from .semantic import run_semantic, run_local_intent
from .nlu import is_negated
from .session import SessionContext, is_context_clear
from .path_policy import AccessPolicy, DEFAULT_WORKSPACE, PathDenied


BANNER = r"""
 __     __ _____ __   __ _
 \ \   / /| ____|\ \ / /| |
  \ \ / / |  _|   \ V / | |
   \ V /  | |___   | |  | |___
    \_/   |_____|  |_|  |_____|

VEYL — Phase 3 (local desktop assistant) — running locally via Ollama
Type a request in plain English, 'history' for actions, or 'quit' to exit.
"""


def choose_pdf_save(source):
    print(f"Editing {source}")
    choice = input("Save a copy [Enter], replace original [r], or cancel [c]? ").strip().lower()
    return {"": "copy", "r": "replace"}.get(choice)


def main():
    print(BANNER)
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
    context = SessionContext()
    apps = AppController()
    window_session = WindowSession()
    def read_command(command):
        if command == 'history':
            print_history()
        else:
            handle_permission(command) or handle_recovery(command) or handle_undo(command)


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
            print_history()
            continue

        if handle_permission(user_input):
            context.clear()
            window_session.clear()
            continue

        if handle_recovery(user_input):
            if user_input.lower() not in {'recycle bin', 'recovery', 'list recovery'}:
                context.clear()
                window_session.clear()
            continue

        if is_context_clear(user_input):
            window_session.clear()
            apps.forget()
        contextual = context.handle(user_input)
        if contextual is not None:
            print(contextual)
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
            fast_result = run_app_command(user_input, apps, classify=planner.classify_app, window_session=window_session)
            if fast_result is None:
                fast_result = run_archive_command(user_input, context=context)
            if fast_result is None:
                fast_result = run_image_command(user_input, context=context)
            if fast_result is None:
                fast_result = run_media_command(user_input, context=context)
            if fast_result is None:
                fast_result = run_conversion_command(user_input, context=context, classify=planner.classify_conversion)
            if fast_result is None:
                fast_result = run_pdf_command(user_input, context.execute, context=context, classify=planner.classify_pdf, choose_save=choose_pdf_save)
            if fast_result is None:
                fast_result = run_file_intent(user_input, execute=context.execute)
            if fast_result is None:
                fast_result = run_fast_command(user_input, execute=context.execute)
            if fast_result is None:
                fast_result = run_local_intent(user_input, read_command, execute=context.execute, context=context)
        except (KeyboardInterrupt, EOFError):
            context.clear()
            window_session.clear()
            print("\nAction cancelled.")
            continue
        except (OSError, ValueError, RuntimeError, TypeError) as exc:
            context.clear()
            window_session.clear()
            print(f"\nRequest refused: {exc}")
            continue
        if fast_result is not None:
            print(f"\nveyl> {fast_result}")
            print(f"[Python | {perf_counter() - started:.2f}s elapsed, including confirmation]")

            continue

        try:
            result = run_semantic(user_input, planner.classify, read_command, execute=context.execute, context=context)
            print(f"\nveyl> {result}")
            print(f"[AI intent + Python | {perf_counter() - started:.2f}s elapsed, including confirmation]")
        except (KeyboardInterrupt, EOFError):
            context.clear()
            window_session.clear()
            print("\nAction cancelled.")
        except Exception as exc:
            context.clear()
            window_session.clear()
            print(f"\nIntent processing failed: {exc}. No additional action attempted.")


if __name__ == "__main__":
    main()
