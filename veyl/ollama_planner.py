"""
ollama_planner.py — Turns a natural language request into a sequence of
proposed tool calls, using a local Ollama model instead of a paid API.

Free, unlimited, runs entirely on your laptop, no internet required after
the model is downloaded. Tradeoff: local models are noticeably less
reliable at tool-calling than Claude — expect more retries/clarifications
on complex multi-step requests. For straightforward file operations it
works fine.

Setup:
    1. Install Ollama: https://ollama.com/download
    2. Pull a tool-capable model, e.g.:
         ollama pull qwen2.5:3b     (default, lightweight)
         ollama pull qwen2.5:7b      (similar size, good at tool calling)
         ollama pull qwen3:4b       (alternative)
    3. Make sure the Ollama app/service is running (it runs a local server
       on http://localhost:11434 automatically after install).
"""

import os
import re
from collections import OrderedDict
from time import monotonic, perf_counter
import platform
from pathlib import Path

from .tools import ollama_tool_schemas
from .semantic import PROMPT
from .performance import ModelSettings, PerformanceStats

CACHE_LIMIT = 32
CACHE_SECONDS = 120
MODEL = os.environ.get("VEYL_MODEL", os.environ.get("NEXUS_MODEL", "qwen2.5:3b"))

SYSTEM_PROMPT = """You are VEYL, an AI that helps a user operate their computer \
through natural language. You do NOT have direct access to the filesystem — you can \
only propose calls to the tools you've been given. You never invent tools that \
aren't in your tool list, and you never ask the user to run shell commands manually.

When a request needs multiple steps (e.g. "find my PDFs and put them in a new \
folder"), call tools one at a time, using the result of one call to inform the \
next. Be conservative: if a request is ambiguous, ask a clarifying question in \
plain text instead of guessing which files to touch.

Use absolute paths or ~/paths, never relative paths. The default approved
workspace is the configured default workspace. Only the user can change access rules via direct
terminal commands. Never claim a permission change succeeded yourself.

After tools have been run and you have their results, give the user a short, \
plain-language summary of what happened.
"""


def _call_ollama(method, *, timeout_seconds=180, **kwargs):
    """Lazy client with finite connect/read/write/pool inactivity timeouts."""
    try:
        import ollama
        import httpx
    except ImportError as exc:
        raise RuntimeError("Ollama client unavailable. Install requirements or use an explicit local command.") from exc
    try:
        timeout = httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds))
        with ollama.Client(timeout=timeout) as client:
            return getattr(client, method)(**kwargs)
    except httpx.TimeoutException as exc:
        raise TimeoutError(f"Ollama did not respond within the configured timeout ({timeout_seconds}s). "
                           "Check the Ollama server or try an explicit local command.") from exc


def _chat(**kwargs):
    return _call_ollama("chat", **kwargs)


def _generate(**kwargs):
    return _call_ollama("generate", **kwargs)


def model_status(*, timeout_seconds=180):
    """Bound the explicit benchmark's model-residency query as well."""
    return _call_ollama("ps", timeout_seconds=timeout_seconds)


def local_tag(name):
    if name and ("cloud" in name.casefold() or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}", name)):
        raise ValueError("Use a local Ollama tag.")
    return name or None


class OllamaPlanner:
    def __init__(self, model: str | None = None, *, settings=None):
        self.model = model or MODEL
        self.fast = None if model else local_tag(os.getenv("VEYL_FAST_MODEL"))
        self.reasoning = None if model else local_tag(os.getenv("VEYL_REASONING_MODEL"))
        self.settings = ModelSettings.load() if settings is None else settings
        self.performance = PerformanceStats()
        self._tools = None
        self._understanding_cache = OrderedDict()

    @property
    def tools(self):
        if self._tools is None:
            self._tools = ollama_tool_schemas()
        return self._tools

    def _measure(self, call, *, warmup=False, **kwargs):
        start = perf_counter()
        try:
            response = call(timeout_seconds=self.settings.timeout_seconds, **kwargs)
        except Exception:
            self.performance.model_result(perf_counter() - start, warmup=warmup, error=True)
            raise
        self.performance.model_result(perf_counter() - start, response, warmup=warmup)
        return response

    def warm_up(self):
        if self.settings.keep_alive == 0:
            return "Warm-up disabled: VEYL_OLLAMA_KEEP_ALIVE is 0."
        self._measure(_generate, warmup=True, model=self.model, prompt="",
                      keep_alive=self.settings.keep_alive, options=self.settings.options())
        return f"Model warm-up completed. Ollama retention: {self.settings.keep_alive}s."

    def classify_pdf(self, text):
        prompt = ("Return JSON for one explicit PDF operation: pdf_rotate(page,angle clockwise), "
                  "pdf_remove(page), pdf_extract(start,end), pdf_page_count. Use intent and target "
                  "plus integer parameters. Copy the target filename verbatim or use it for context. "
                  "When the user gives no filename always set target to it. Example: "
                  "'Turn the second page sideways clockwise' => "
                  '{"intent":"pdf_rotate","target":"it","page":2,"angle":90}. '
                  "Use clarify for ambiguous, unsupported, compound or negated requests.")
        return self._classify(text, prompt)

    def classify_conversion(self, text):
        prompt = ('Return JSON with exactly intent, source, format, all strings. '
                  'For one requested file conversion use intent convert, copy the literal filename '
                  'or pronoun and target format from the user. Do not invent names. '
                  'For anything ambiguous, compound, negated, or informational use intent clarify '
                  'and empty source and format. Example: "I need photo.png as a jpg" -> '
                  '{"intent":"convert","source":"photo.png","format":"jpg"}.')
        try:
            return self._classify(text, prompt)
        except Exception as exc:
            raise ValueError("Local AI unavailable; try an explicit conversion command.") from exc

    def classify_app(self, text):
        prompt = ('Return exactly two JSON strings: intent and application. '
                  'Intent is open, close or clarify. Copy the literal supported app name '
                  'or explicit app reference from the request. Do not invent applications. '
                  'Use clarify for ambiguous or compound requests.')
        try:
            return self._classify(text, prompt)
        except Exception as exc:
            raise ValueError("Local AI unavailable; try an explicit app command.") from exc

    def clear_understanding_cache(self):
        self._understanding_cache.clear()

    def select_model(self, text, *, goal=False):
        complex_request = (goal or len(text.split()) > 14 or
                           re.search(r"\b(it|those|them|that|there|previous|instead|actually|except|then|and|after|before|also)\b", text, re.I))
        return (self.reasoning if complex_request else self.fast) or self.model

    def describe_goal(self, text, prompt):
        """Return an untrusted description for the folder planner."""
        return self._classify(text, prompt, prediction_limit=1600, goal=True)

    def understand(self, text, *, contextual=False):
        from .understanding import decode, fallback_allowed, model_prompt
        if not fallback_allowed(text):
            raise ValueError("Unsupported or ambiguous request.")
        # Cache only the exact, grounded interpretation. Never cache a
        # resolved path, confirmation, tool result, or incomplete dialogue.
        key = (self.select_model(text, goal=contextual), self.settings, text)
        cached = self._understanding_cache.pop(key, None)
        if cached is not None and monotonic() <= cached[0]:
            try:
                interpretation = decode(cached[1], text)
                if interpretation is not None and not interpretation.missing:
                    self._understanding_cache[key] = cached
                    self.performance.cache_hits += 1
                    return cached[1]
            except (ValueError, RuntimeError, OSError):
                pass
        self.performance.cache_misses += 1
        from .argument_binding import LOCAL
        from .nlu import strict_json
        from .understanding import INTENT_SCHEMA, OPERATIONS, argument_prompt
        raw = self._classify(text, model_prompt(self.settings.compact_prompt), goal=contextual,
                             schema=INTENT_SCHEMA)
        try:
            decision = strict_json(raw)
        except (TypeError, ValueError):
            return raw
        if isinstance(decision, dict) and set(decision) == {"intent"}:
            intent = decision["intent"]
            if isinstance(intent, str) and intent in OPERATIONS and intent not in LOCAL:
                raw = self._classify(text, argument_prompt(intent), goal=contextual)
                proposal = strict_json(raw)
                if not isinstance(proposal, dict) or proposal.get("intent") not in (intent, "clarify"):
                    raise ValueError("The argument extractor changed the action.")
        try:
            interpretation = decode(raw, text)
            if interpretation is not None and not interpretation.missing:
                self._understanding_cache[key] = (monotonic() + CACHE_SECONDS, raw)
                while len(self._understanding_cache) > CACHE_LIMIT:
                    self._understanding_cache.popitem(last=False)
        except (ValueError, RuntimeError, OSError, TypeError):
            pass
        return raw

    def classify(self, text):
        return self._classify(text, PROMPT)

    def _classify(self, text, prompt, *, prediction_limit=350, goal=False, schema=None):
        response = self._measure(
            _chat, model=self.select_model(text, goal=goal),
            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": text}],
            format=schema or "json", options=self.settings.options(prediction_limit=prediction_limit),
            keep_alive=self.settings.keep_alive)
        return response["message"]["content"]

    def run_turn(self, messages: list[dict]) -> dict:
        """Send the conversation so far to the local model and get back its
        next move (either tool_calls to execute, or a plain text reply)."""
        os_context = f"\nHost operating system: {platform.system()}. Home directory: {Path.home()}."
        if os.name == "nt":
            os_context += " Use Windows absolute paths such as C:/Users/ or ~/ paths. Do not assume Linux."
        else:
            os_context += " Use native absolute paths or ~/ paths."
        full_messages = [{"role": "system", "content": SYSTEM_PROMPT + os_context}] + messages
        response = self._measure(
            _chat, model=self.model,
            messages=full_messages,
            tools=self.tools,
            options=self.settings.options(temperature=0.1),
            keep_alive=self.settings.keep_alive,
        )
        return response["message"].model_dump(exclude_none=True)
