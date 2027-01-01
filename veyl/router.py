"""Shared terminal/desktop routing; the model is used only after local parsing."""
from time import perf_counter

from .performance import PerformanceStats
from .app_commands import run_app_command
from .archive_commands import run_archive_command
from .conversion_commands import run_conversion_command
from .discovery_commands import run_discovery_command
from .fast_path import run_fast_command
from .image_commands import run_image_command
from .language import run_file_intent
from .media_commands import run_media_command
from .pdf_commands import run_pdf_command
from .semantic import run_local_intent
from .screen_context import looks_like_screen_request, run_screen_command
from .ui_controls import looks_like_control_request, run_control_command
from .understanding import propose, unsafe_request
from .nlu import is_negated
from .routing_types import NEEDS_UNDERSTANDING
from .workflows import offer_workflow
from .help_commands import run_help_command


def route_request(text, *, planner, context, apps, window_session, read_command,
                  request_user=None, choose_save=None, allow_model=True):
    help_reply = run_help_command(text)
    if help_reply is not None:
        return help_reply
    stats = getattr(planner, "performance", None)
    if isinstance(stats, PerformanceStats) and allow_model:
        command = " ".join(text.casefold().split()).rstrip(".!")
        if command == "model routing":
            return (f"Short requests: {planner.select_model('simple')}\n"
                    f"Follow-ups and goals: {planner.select_model('', goal=True)}")
        if command in {"performance", "performance status", "show performance"}:
            return stats.describe(planner.settings)
        if command == "performance reset":
            stats.reset()
            return "Performance counters reset."
        if command in {"warm up model", "warm up ollama"}:
            try:
                return planner.warm_up()
            except Exception as exc:
                return f"Model warm-up unavailable: {exc}"
        started, before = perf_counter(), stats.inference_calls
        try:
            return _route_request(text, planner=planner, context=context, apps=apps,
                                  window_session=window_session, read_command=read_command,
                                  request_user=request_user, choose_save=choose_save,
                                  allow_model=allow_model)
        finally:
            stats.route_result(perf_counter() - started, stats.inference_calls > before)
    return _route_request(text, planner=planner, context=context, apps=apps,
                          window_session=window_session, read_command=read_command,
                          request_user=request_user, choose_save=choose_save,
                          allow_model=allow_model)


def _route_request(text, *, planner, context, apps, window_session, read_command,
                   request_user=None, choose_save=None, allow_model=True):
    def route(request, model_allowed):
        return route_request(request, planner=planner, context=context, apps=apps,
                             window_session=window_session, read_command=read_command,
                             request_user=request_user, choose_save=choose_save,
                             allow_model=model_allowed)

    previous = getattr(context, "resume_route", None)
    context.resume_route = lambda: route(text, allow_model)
    try:
        if is_negated(text) or unsafe_request(text):
            # A narrow first-person question may only collect missing details.
            if allow_model and context is not None:
                from .creation_dialogue import document_question
                try:
                    draft = document_question(text, context)
                except (OSError, ValueError, RuntimeError) as exc:
                    return f"File request refused: {exc}"
                if draft is not None:
                    return draft
            return "No action taken. Please clarify your request."
        # Screen pixels require a direct user request, never a model-generated
        # follow-up, workflow step, or OCR-derived command.
        if allow_model:
            controls = run_control_command(text, request_user=request_user)
            if controls is not None:
                return controls
        if looks_like_control_request(text):
            return "Control inspection must be a direct, supported user request. No action taken."
        if allow_model:
            screen = run_screen_command(text, request_user=request_user)
            if screen is not None:
                return screen
        if looks_like_screen_request(text):
            return ("Screen requests must be direct and supported. No action taken. "
                    "Try read screen, find Save as on screen, or read window Notepad.")
        if allow_model and text.strip().casefold() == "semantic status":
            from .conversation import semantic_status
            return semantic_status()
        if allow_model and context is not None:
            from .followups import start_followup
            try:
                reply = start_followup(text, context, request_user)
                if reply is not None:
                    return reply
            except (ValueError, OSError, RuntimeError) as exc:
                return f"Request refused: {exc}"
        if allow_model and context is not None:
            from .app_commands import offer_apps
            proposed = offer_apps(text, context, apps, planner, request_user)
            if proposed is not None:
                return proposed
            from .goals import offer_goal
            goal = offer_goal(text, context, planner)
            if goal is not None:
                return goal
        workflow = offer_workflow(text, context, planner.understand if allow_model else None)
        if workflow is not None:
            return workflow
        if allow_model:
            from .creation_dialogue import start_document
            try:
                from .conversation import partial_request
                reply = partial_request(text, context, lambda command: route(command, False))
                if reply is None:
                    reply = start_document(text, context)
            except (ValueError, OSError, RuntimeError) as exc:
                return f"File request refused: {exc}"
            if reply is not None:
                return reply
        for action in (
            lambda: run_app_command(text, apps, request_user=request_user, window_session=window_session),
            lambda: run_discovery_command(text, context, defer_unmatched=allow_model),
            lambda: run_archive_command(text, context=context, request_user=request_user),
            lambda: run_image_command(text, context=context, request_user=request_user),
            lambda: run_media_command(text, context=context, request_user=request_user),
            lambda: run_conversion_command(text, context=context, request_user=request_user, defer_unmatched=allow_model),
            lambda: run_pdf_command(text, context.execute, context=context,
                                    request_user=request_user, choose_save=choose_save, defer_unmatched=allow_model),
            lambda: run_file_intent(text, execute=context.execute, context=context),
            lambda: run_fast_command(text, execute=context.execute),
            lambda: run_local_intent(text, read_command, execute=context.execute, context=context),
        ):
            result = action()
            if result is not None:
                if result is NEEDS_UNDERSTANDING:
                    break
                return result
        if not allow_model:
            return "The requested operation isn't available. No action taken."
        from .conversation import semantic_request
        suggestion = semantic_request(text, context, lambda command: route(command, False))
        if suggestion is not None:
            return suggestion
        from .ollama_planner import OllamaPlanner
        classify = planner.understand
        if isinstance(planner, OllamaPlanner) and (getattr(context, "selection", ())
                                                  or getattr(context, "paused", None)):
            # Only select a model locally. No history, filenames or selection data are appended.
            classify = lambda value: planner.understand(value, contextual=True)
        return propose(text, classify, context, lambda command: route(command, False))
    finally:
        context.resume_route = previous
