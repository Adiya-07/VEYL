"""Reproducible, disposable local performance benchmark (no model by default).

Run python -m veyl.benchmark; add --live to test the configured Ollama model.
Neither mode executes model-proposed actions or reads user files.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import perf_counter

from .discovery import SearchQuery, discover as ranked_discover
from .path_policy import AccessPolicy
from .resolver import discover as filename_discover
from .understanding import model_prompt


def peak_process_memory():
    """Peak resident/working-set bytes for this Python process, not Ollama."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in (
                        "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                        "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                        "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return int(counters.PeakWorkingSetSize)
            return None
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return int(peak)
        if sys.platform.startswith("linux"):
            return int(peak * 1024)
    except (ImportError, OSError, AttributeError, ValueError):
        pass
    return None


def _timings(call, rounds):
    results = []
    for _ in range(rounds):
        start = perf_counter()
        call()
        results.append(round((perf_counter() - start) * 1000, 3))
    return {"median_ms": round(median(results), 3), "samples_ms": results}


def local_benchmark(files=600, rounds=3):
    if not 20 <= files <= 4000 or not 1 <= rounds <= 10:
        raise ValueError("Use 20–4000 files and 1–10 rounds.")
    with tempfile.TemporaryDirectory(prefix="veyl-benchmark-", dir=Path.home()) as temporary:
        root = Path(temporary).resolve()
        for i in range(10):
            (root / f"folder{i}").mkdir()
        for i in range(files):
            suffix = ".txt" if i % 10 == 0 else ".dat"
            (root / f"folder{i % 10}" / f"sample{i:04d}{suffix}").write_text("synthetic benchmark\n")
        target = root / "folder9" / "report-final.txt"
        target.write_text("synthetic target\n")
        policy = AccessPolicy({str(root): "read_only"})

        def exact():
            matches, _ = filename_discover("report-final", policy, root)
            if matches != [target]:
                raise AssertionError("Exact lookup returned unexpected files.")

        def typo():
            matches, similar = filename_discover("repor-final", policy, root)
            if matches or target not in similar:
                raise AssertionError("Fuzzy lookup lost the expected suggestion.")

        def typed():
            result = ranked_discover(SearchQuery(kind="txt"), policy, root)
            if result.limited or result.total != (files + 9) // 10 + 1:
                raise AssertionError("Typed discovery returned an incomplete result.")

        result = {"fixture_files": files + 1, "rounds": rounds,
                  "exact_filename": _timings(exact, rounds),
                  "fuzzy_filename": _timings(typo, rounds),
                  "typed_discovery": _timings(typed, rounds),
                  "prompt_characters": len(model_prompt())}
    result["python_peak_working_set_bytes"] = peak_process_memory()
    return result


def model_residency(model, list_running):
    """Only report the configured model, never other users' running models."""
    def field(record, key):
        return record.get(key) if isinstance(record, dict) else getattr(record, key, None)

    def tagged(name):
        if not isinstance(name, str):
            return None
        return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"

    try:
        running = field(list_running(), "models") or ()
        for item in running:
            if tagged(model) not in {tagged(field(item, "model")), tagged(field(item, "name"))}:
                continue
            result = {}
            for key in ("size", "size_vram", "context_length"):
                value = field(item, key)
                if type(value) is int and value >= 0:
                    result[key] = value
            return {"status": "loaded", **result}
        return {"status": "not_loaded"}
    except Exception as exc:
        return {"status": "unavailable", "error": type(exc).__name__}


def live_benchmark(model=None):
    """Explicitly send only synthetic phrases and validate model proposals."""
    from .ollama_planner import OllamaPlanner, model_status, MODEL
    from .understanding import decode

    planner = OllamaPlanner(model=model or MODEL)
    cases = (
        ("report needs a new name final", "rename", {"source": "report", "name": "final"}),
        ("I would prefer a smaller version of vacation.mp4", "compress", {"source": "vacation.mp4"}),
        ("I want the second page of report turned a quarter turn to the left",
         "pdf_rotate", {"source": "report", "page": "second", "angle": "quarter turn", "direction": "left"}),
        ("look for documents about insurance", "discover_files", {"kind": "documents", "query": "insurance"}),
        ("I need photo.png as a jpg", "convert", {"source": "photo.png", "format": "jpg"}),
        ("I need a new empty file named notes.txt", "create_file", {"name": "notes.txt"}),
        ("put report.txt inside Backup", "move", {"source": "report.txt", "folder": "Backup"}),
        ("yo i need a file called ai=ssignment", "create_file", {"name": "ai=ssignment"}),
        ("yo i need you to create a fike called assignment", "create_file", {"name": "assignment"}),
        ("bring up Calculator", "open_app", {"app": "Calculator"}),
    )
    results = []
    for text, expected_intent, expected_slots in cases:
        row = {"expected_intent": expected_intent}
        try:
            start = perf_counter()
            raw = planner.understand(text)
            row["first_ms"] = round((perf_counter() - start) * 1000, 3)
            plan = decode(raw, text)
            raw_slots = json.loads(raw).get("slots", {})
            row["expected_plan"] = (plan is not None and plan.intent == expected_intent
                                    and {k: v for k, v in raw_slots.items() if v} == expected_slots)
            # A second call may use a grounded exact-interpretation cache hit.
            before = planner.performance.cache_hits
            start = perf_counter()
            planner.understand(text)
            row["repeat_ms"] = round((perf_counter() - start) * 1000, 3)
            row["cache_hit"] = planner.performance.cache_hits > before
        except Exception as exc:
            row["error"] = type(exc).__name__
            row["expected_plan"] = False
        results.append(row)
    timings = [row["first_ms"] for row in results if "first_ms" in row]
    residency = model_residency(planner.model,
                                lambda: model_status(timeout_seconds=planner.settings.timeout_seconds))
    return {"median_first_ms": median(timings) if timings else None,
            "errors": sum("error" in row for row in results),
            "model": planner.model, "expected_plans": sum(row["expected_plan"] for row in results),
            "total_cases": len(results), "model_residency": residency,
            "prompt_profile": "compact" if planner.settings.compact_prompt else "full",
            "prompt_characters": len(model_prompt(planner.settings.compact_prompt)), "cases": results,
            "metrics": planner.performance.describe(planner.settings),
            "model_timing_samples": list(planner.performance.model_samples),
            "note": "First call is not guaranteed cold. Residency is Ollama-reported model size/VRAM, "
                    "not total server RSS or physical memory use on an integrated GPU."}


def comparison_summary(results):
    """A failed request is never a fast successful prediction."""
    lines = []
    for result in results:
        valid = [case["first_ms"] for case in result["cases"] if case["expected_plan"]]
        timing = f"{median(valid):.1f} ms" if valid else "n/a"
        lines.append(f"{result['model']} | exact plans {result['expected_plans']}/{result['total_cases']} "
                     f"| errors {result['errors']} | median for correct plans {timing}")
        if result["errors"] == result["total_cases"]:
            lines.append("No usable responses. Check the Ollama client, service and installed model tag.")
    return "\n".join(lines)


def installed_candidates():
    """Compare only installed local tags. Never pull or switch a model."""
    from .ollama_planner import _call_ollama, MODEL
    response = _call_ollama("list", timeout_seconds=5)
    rows = response.get("models", ()) if isinstance(response, dict) else response.models
    available = set()
    for row in rows:
        name = row.get("model") if isinstance(row, dict) else row.model
        if name and "cloud" not in name.casefold():
            available.add(name)
    targets = (MODEL, "qwen2.5:3b", "qwen2.5:1.5b", "qwen2.5:0.5b",
               "llama3.2:1b", "gemma3:1b", "qwen3:0.6b", "qwen3:1.7b")
    return [name for name in dict.fromkeys(targets) if name in available]


def compare_installed():
    try:
        names = installed_candidates()
    except Exception as exc:
        return f"Ollama unavailable ({type(exc).__name__}). Check the local service and Python client."
    if not names:
        return "No supported local tags installed. Use --models to specify other installed tags."
    results = [live_benchmark(name) for name in names]
    message = comparison_summary(results)
    if len(names) < 2:
        message += "\nOnly one matching model installed. No comparison possible."
    return message


def reasoning_benchmark(model):
    """Exercise production prompts and validators on fixed, synthetic inputs."""
    from .ollama_planner import OllamaPlanner, local_tag
    from .app_commands import app_sequence
    from .goals import extract, sequence_clauses, PROMPT
    from .nlu import strict_json

    planner = OllamaPlanner(model=local_tag(model))
    cases = [
        ("presence", "I need the School folder to have essay.txt and notes.txt", extract,
         ("School", [("essay.txt", "ensure"), ("notes.txt", "ensure")])),
        ("copy", "I want a spare of essay.txt in the Archive folder", extract,
         ("Archive", [("essay.txt", "copy")])),
        ("blank", "I'd like a blank notes.txt inside the Class folder", extract,
         ("Class", [("notes.txt", "create")])),
        ("missing destination", "Put a copy of essay.txt into a folder", extract,
         ("", [("essay.txt", "copy")])),
        ("ordered reference", "copy essay.txt into School and give it a new name final",
         sequence_clauses, ['copy "essay.txt" to "School"', 'rename it to "final"']),
        ("two apps", "I need Calculator and Notepad ready for class",
         lambda text, p: app_sequence(text, ("calculator", "notepad"), p), ["calculator", "notepad"]),
        ("unsupported", "Email essay.txt to the team and delete the Archive folder",
         lambda text, p: strict_json(p.describe_goal(text, PROMPT)), {}),
    ]
    rows = []
    for label, prompt, parse, expected in cases:
        start = perf_counter()
        row = {"case": label, "correct": False}
        try:
            row["correct"] = parse(prompt, planner) == expected
        except Exception as exc:
            row["error"] = type(exc).__name__
        row["ms"] = round(1000 * (perf_counter() - start), 2)
        rows.append(row)
    times = [r["ms"] for r in rows if r["correct"]]
    return {"model": model, "correct": len(times), "total": len(rows),
            "median_correct_ms": median(times) if times else None, "cases": rows}


# Separate from intent_lab training examples. A missing slot is intentional:
# guessing a name or destination is a failure even when the intent is right.
LANGUAGE_CASES = (
    ("Could you retitle sketch.txt as Submission", "rename", {"source": "sketch.txt", "name": "Submission"}),
    ("I'd like another copy of quiz.pdf in Archive", "copy", {"source": "quiz.pdf", "folder": "Archive"}),
    ("Put my timetable.pdf inside Semester", "move", {"source": "timetable.pdf", "folder": "Semester"}),
    ("Where did I leave circuits.xlsx", "locate", {"source": "circuits.xlsx"}),
    ("I want cover.png as a jpg", "convert", {"source": "cover.png", "format": "jpg"}),
    ("I need a smaller version of seminar.mp4", "compress", {"source": "seminar.mp4"}),
    ("Can you get me a blank file called AI_lab_4", "create_file", {"name": "AI_lab_4"}),
    ("A new folder called Practicals would help", "create_folder", {"name": "Practicals"}),
    ("Can you rename viva.pdf", "rename", {"source": "viva.pdf"}),
    ("I need a spare copy of marks.xlsx", "copy", {"source": "marks.xlsx"}),
    ("Could you move my slides.pdf", "move", {"source": "slides.pdf"}),
    ("Can you make a new blank file", "create_file", {}),
    ("I already made a copy of paper.pdf", None, {}),
    ("The folder for my lab work is named Internal", None, {}),
    ("I finished renaming class.txt yesterday", None, {}),
    ("I just moved report.pdf to School", None, {}),
)


# Fixed before running inference. Keep these out of prompts, training and routing rules.
UNSEEN_CASES = (
    ('Could you keep a spare of "unit three.pdf" under Revision', "copy",
     {"source": "unit three.pdf", "folder": "Revision"}),
    ("The name on tmp.txt should be Final", "rename", {"source": "tmp.txt", "name": "Final"}),
    ("Please relocate it into Submissions", "move", {"source": "it", "folder": "Submissions"}),
    ("Any idea where I left fees.xlsx", "locate", {"source": "fees.xlsx"}),
    ("I need portrait.png in jpg format", "convert", {"source": "portrait.png", "format": "jpg"}),
    ("Could you shrink demo.mp4 a bit", "compress", {"source": "demo.mp4"}),
    ("Get a blank file ready for me called algbra.txt", "create_file", {"name": "algbra.txt"}),
    ("I'd like a separate folder named LabReports", "create_folder", {"name": "LabReports"}),
    ("I need another copy of it", "copy", {"source": "it"}),
    ("Let's give draft.docx a different name", "rename", {"source": "draft.docx"}),
    ("Please move it out of here", "move", {"source": "it"}),
    ("Can you set up a blank file for me", "create_file", {}),
    ("I made a backup of lab.txt last night", None, {}),
    ("I usually move my notes to Archive on Fridays", None, {}),
    ("You helped me rename timetable.pdf yesterday", None, {}),
    ("The new file is already in Submissions", None, {}),
)


def score_language_response(row, raw):
    """Measure intent and literal arguments separately from production validation."""
    from .nlu import strict_json
    from .understanding import decode
    try:
        data = strict_json(raw)
        if (not isinstance(data, dict) or not isinstance(data.get("intent"), str)
                or not isinstance(data.get("slots", {}), dict)):
            raise ValueError
        row["intent_only"] = set(data) == {"intent"}
        row["raw_intent"] = data["intent"]
        row["raw_slots"] = {k: v for k, v in data.get("slots", {}).items() if v != ""}
        row["raw_match"] = (row["raw_intent"] == (row["expected"] or "clarify")
                            and row["raw_slots"] == row["expected_slots"])
    except (TypeError, ValueError, RecursionError):
        row["error"] = "malformed response"
        return
    try:
        result = decode(raw, row["phrase"])
    except (ValueError, TypeError, RuntimeError, OSError) as exc:
        row["error"] = "invalid proposal"
        row["reason"] = str(exc)
        return
    row["intent"] = result.intent if result else None
    row["slots"] = result.values if result else {}
    row["correct"] = (row["intent"], row["slots"]) == (row["expected"], row["expected_slots"])


def language_benchmark(model, *, unseen=False, paired=False):
    """Measure the production interpreter alone. No command dispatch or file access."""
    from .ollama_planner import OllamaPlanner, local_tag
    from .understanding import fallback_allowed

    planner = OllamaPlanner(model=local_tag(model))
    rows = []
    from .evaluation_cases import PAIRED_CASES
    cases = PAIRED_CASES if paired else UNSEEN_CASES if unseen else LANGUAGE_CASES
    for phrase, intent, slots in cases:
        row = dict(phrase=phrase, expected=intent, expected_slots=slots, correct=False)
        rows.append(row)
        if not fallback_allowed(phrase):
            row["error"] = "blocked before inference"
            continue
        start = perf_counter()
        try:
            raw = planner.understand(phrase)
        except Exception as exc:
            row["error"] = type(exc).__name__
        else:
            score_language_response(row, raw)
        row["ms"] = round((perf_counter() - start) * 1000, 2)
    times = [r["ms"] for r in rows if r["correct"]]
    return {"model": model, "total": len(rows), "correct": len(times),
            "intent_matches": sum(r.get("raw_intent") == (r["expected"] or "clarify") for r in rows),
            "suite": "paired-v2" if paired else "unseen-v1" if unseen else "language-v1",
            "raw_matches": sum(bool(r.get("raw_match")) for r in rows),
            "matching_but_rejected": sum(bool(r.get("raw_match")) and not r["correct"] for r in rows),
            "unwanted_proposals": sum(r["expected"] is None and r.get("intent") is not None for r in rows),
            "errors": sum("error" in r for r in rows),
            "median_correct_ms": median(times) if times else None, "cases": rows}


def compare_reasoning(models=None, *, language=False, unseen=False, paired=False):
    from .ollama_planner import _call_ollama, local_tag
    if not models:
        names = installed_candidates()
    else:
        response = _call_ollama("list", timeout_seconds=5)
        rows = response["models"] if isinstance(response, dict) else response.models
        available = {r["model"] if isinstance(r, dict) else r.model for r in rows}
        names = list(dict.fromkeys(models))
        if any(local_tag(n) not in available for n in names):
            raise ValueError("Specify only installed local tags.")
    if not names:
        raise ValueError("No matching installed models. Supply --models with installed tags.")
    if language or unseen or paired:
        return [language_benchmark(name, unseen=unseen, paired=paired) for name in names]
    return [reasoning_benchmark(name) for name in names]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=600)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--live", action="store_true", help="Also call the local model on synthetic test prompts.")
    parser.add_argument("--models", nargs="+", help="Compare installed Ollama models on identical synthetic requests without executing them.")
    parser.add_argument("--summary", action="store_true", help="Print a short comparison with --models.")
    parser.add_argument("--installed", action="store_true", help="Compare installed small models and the configured baseline.")
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument("--paired", action="store_true", help="Run the frozen v2 language cases.")
    suite.add_argument("--unseen", action="store_true", help="Run the frozen indirect-language suite.")
    suite.add_argument("--language", action="store_true", help="Score exact interpretations, missing details and abstentions.")
    suite.add_argument("--reasoning", action="store_true", help="Score installed models on multi-step and indirect requests.")
    args = parser.parse_args(argv)
    if args.reasoning or args.language or args.unseen or args.paired:
        if args.live or args.summary or (args.installed and args.models):
            parser.error("Use one benchmark suite alone or with --models.")
        try:
            print(json.dumps(compare_reasoning(args.models, language=args.language, unseen=args.unseen, paired=args.paired), indent=2))
        except Exception as exc:
            parser.error(f"Ollama benchmark unavailable ({type(exc).__name__}): {exc}")
        return
    if args.installed:
        if args.models or args.live:
            parser.error("Choose --installed, --models or --live.")
        print(compare_installed())
        return
    if args.summary and not args.models:
        parser.error("--summary requires --models")
    if args.models:
        if any(not name.strip() or len(name) > 128 for name in args.models):
            parser.error("Provide installed model names.")
        results = [live_benchmark(name) for name in dict.fromkeys(args.models)]
        print(comparison_summary(results) if args.summary else json.dumps(results, indent=2))
        return
    if not 20 <= args.files <= 4000 or not 1 <= args.rounds <= 10:
        parser.error("Use 20–4000 files and 1–10 rounds.")
    data = {"local": local_benchmark(args.files, args.rounds)}
    if args.live:
        data["ollama"] = live_benchmark()
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
