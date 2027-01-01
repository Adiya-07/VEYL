"""Bounded, in-process performance counters; no request text or paths retained."""
from collections import deque
from dataclasses import dataclass
import math
import os
import re
from statistics import median

SAMPLE_LIMIT = 128


@dataclass(frozen=True)
class ModelSettings:
    keep_alive: int = 600
    num_ctx: int = 4096
    num_thread: int | None = None
    warnings: tuple[str, ...] = ()
    compact_prompt: bool = True
    timeout_seconds: int = 180

    @classmethod
    def load(cls, environ=None):
        environ = os.environ if environ is None else environ
        warnings = []
        raw = environ.get("VEYL_OLLAMA_KEEP_ALIVE", "10m")
        match = re.fullmatch(r"(\d{1,4})([smh]?)", raw)
        seconds = (int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[match[2]]
                   if match else -1)
        if not 0 <= seconds <= 3600:
            warnings.append("Invalid VEYL_OLLAMA_KEEP_ALIVE; using 10m.")
            seconds = 600

        def integer(name, default, low, high):
            value = environ.get(name)
            if value is None:
                return default
            if re.fullmatch(r"\d{1,5}", value) and low <= int(value) <= high:
                return int(value)
            warnings.append(f"Invalid {name}; using default.")
            return default

        context = integer("VEYL_OLLAMA_CONTEXT", 4096, 4096, 8192)
        threads = integer("VEYL_OLLAMA_THREADS", None, 1, 64)
        timeout = integer("VEYL_OLLAMA_TIMEOUT", 180, 15, 600)
        profile = environ.get("VEYL_OLLAMA_PROMPT", "compact").casefold()
        if profile not in {"compact", "full"}:
            warnings.append("Invalid VEYL_OLLAMA_PROMPT; using compact.")
            profile = "compact"
        return cls(keep_alive=seconds, num_ctx=context, num_thread=threads,
                   warnings=tuple(warnings), compact_prompt=profile == "compact", timeout_seconds=timeout)

    def options(self, temperature=0, *, prediction_limit=None):
        options = {"temperature": temperature, "num_ctx": self.num_ctx}
        if prediction_limit is not None:
            options["num_predict"] = prediction_limit
        if self.num_thread is not None:
            options["num_thread"] = self.num_thread
        return options


def _number(response, name):
    """Accept Ollama's mapping or typed response without requiring its client."""
    value = response.get(name) if isinstance(response, dict) else getattr(response, name, None)
    return value if type(value) is int and value >= 0 else None


def _summary(values):
    if not values:
        return "n/a"
    ordered = sorted(values)
    return (f"p50 {median(ordered):.1f} ms, "
            f"p95 {ordered[math.ceil(len(ordered) * .95) - 1]:.1f} ms (n={len(ordered)})")


class PerformanceStats:
    def __init__(self):
        self.reset()

    def reset(self):
        self.inference_calls = self.inference_errors = self.warmups = self.warmup_errors = 0
        self.cache_hits = self.cache_misses = 0
        self.local_routes = self.model_routes = 0
        self.route_samples = deque(maxlen=SAMPLE_LIMIT)
        self.model_samples = deque(maxlen=SAMPLE_LIMIT)
        self.warmup_samples = deque(maxlen=SAMPLE_LIMIT)

    def model_result(self, elapsed, response=None, *, warmup=False, error=False):
        if warmup:
            self.warmups += 1
            self.warmup_errors += int(error)
        else:
            self.inference_calls += 1
            self.inference_errors += int(error)
        if error:
            return
        sample = {"wall_ms": elapsed * 1000}
        for key in ("total_duration", "load_duration", "prompt_eval_duration", "eval_duration",
                    "prompt_eval_count", "eval_count"):
            value = _number(response, key)
            if value is not None:
                sample[key] = value
        (self.warmup_samples if warmup else self.model_samples).append(sample)

    def route_result(self, elapsed, model_used):
        if model_used:
            self.model_routes += 1
        else:
            self.local_routes += 1
        self.route_samples.append((elapsed * 1000, model_used))

    def describe(self, settings):
        messages = [
            "VEYL performance (this session; no command text retained)",
            f"Routed requests: {self.local_routes} without inference, {self.model_routes} with inference.",
            f"Interpretation cache: {self.cache_hits} hits, {self.cache_misses} misses.",
            f"Ollama inference calls: {self.inference_calls} ({self.inference_errors} errors).",
            f"Explicit warm-ups: {self.warmups} ({self.warmup_errors} errors).",
            "Local route time (includes any confirmation): "
            + _summary([ms for ms, used in self.route_samples if not used]),
            "Model-assisted route time (includes any confirmation): "
            + _summary([ms for ms, used in self.route_samples if used]),
            "Inference wall time: " + _summary([s["wall_ms"] for s in self.model_samples]),
            "Ollama model load time: "
            + _summary([s["load_duration"] / 1e6 for s in self.model_samples if "load_duration" in s]),
            "Ollama prompt processing: "
            + _summary([s["prompt_eval_duration"] / 1e6 for s in self.model_samples if "prompt_eval_duration" in s]),
            "Ollama generation: "
            + _summary([s["eval_duration"] / 1e6 for s in self.model_samples if "eval_duration" in s]),
        ]
        if self.model_samples:
            latest = self.model_samples[-1]
            tokens = latest.get("prompt_eval_count"), latest.get("eval_count")
            if all(value is not None for value in tokens):
                messages.append(f"Latest inference tokens: {tokens[0]} input, {tokens[1]} output.")
        messages.append(f"Context: {settings.num_ctx} tokens; keep alive: {settings.keep_alive}s; "
                        f"threads: {settings.num_thread or 'automatic'}; "
                        f"prompt: {'compact' if settings.compact_prompt else 'full'}.")
        messages.append(f"Ollama HTTP inactivity timeout: {settings.timeout_seconds}s (connect up to 5s).")
        messages.append("Timing samples retain the most recent 128 successful calls/routes. "
                        "Context-only commands and filesystem work done outside routing are not timed.")
        messages.extend(settings.warnings)
        return "\n".join(messages)
