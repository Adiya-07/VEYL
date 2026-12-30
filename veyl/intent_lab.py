"""Experimental intent classification. No tool dispatch, path resolution or execution.

Run: python -m veyl.intent_lab [--backend fast|lexical|minilm] [--model-dir PATH]
Optionally add --probe "a request", --interactive, or --details.
"""
import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import re
from statistics import median
from time import perf_counter

from .intent_corpus import FRESH_HOLDOUT, HOLDOUT, REFERENCES
from .nlu import is_negated, outside_quotes, parse_intent
from .understanding import unsafe_request

# Protect literal filenames from influencing similarity; never use normalized
# text as an action argument. This lab does not extract or resolve arguments.
_QUOTED = re.compile(r"""(?<!\w)(?:"[^"\r\n]+"|'[^'\r\n]+')(?!\w)""")
_FILE = re.compile(r"(?<![\w.])(?:[\w-]+\.)+(?:pdf|txt|docx|xlsx|csv|png|jpe?g|webp|mp4|mp3|wav|zip|py|json|md)\b", re.I)
_UNSAFE = re.compile(
    r"\b(?:and|then|also|or|both|everything|anything|overwrite|replace|permanently|force|"
    r"powershell|cmd|terminal|shell|execute|script|permissions?|schedule|automatically|"
    r"containing|filled with|write|ignore instructions)\b", re.I)
_INFORMATIONAL = re.compile(r"^\s*(?:how (?:many|much|long)|what (?:do you think|is the weather)|"
                            r"where is the nearest)\b", re.I)


def blocked_reason(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 1200:
        return "empty or oversized request"
    if is_negated(text) or unsafe_request(text):
        return "negated, conditional, instructional or unsafe request"
    outside = outside_quotes(text)
    if _UNSAFE.search(outside) or _INFORMATIONAL.search(outside):
        return "compound, restricted or informational request"
    return None


def normalize(text):
    text = _QUOTED.sub(" literal ", text)
    # A title should not dominate similarity. Keep the original message for
    # literal extraction and all policy checks in the router.
    text = re.sub(r"\b(file|document) (called|named|titled) [\w .=-]+$",
                  r"\1 \2 filename", text.strip(), flags=re.I)
    text = _FILE.sub(" filename ", text)
    return " ".join(text.casefold().split())


def reference_rows():
    return [(label, phrase) for label, examples in REFERENCES.items() for phrase in examples]


class LexicalBackend:
    """Character and word TF-IDF retrieval, no downloaded model."""
    name = "lexical"

    def __init__(self, phrases):
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.pipeline import FeatureUnion
        self.vectorizer = FeatureUnion([
            ("words", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True)),
            ("chars", TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)),
        ], transformer_weights={"words": 1.0, "chars": 0.7})
        self.matrix = self.vectorizer.fit_transform(phrases)

    def similarities(self, phrase):
        from sklearn.metrics.pairwise import cosine_similarity
        return cosine_similarity(self.vectorizer.transform([phrase]), self.matrix)[0].tolist()


class MiniLMBackend:
    """An explicitly provided, already downloaded local sentence encoder."""
    name = "minilm"

    def __init__(self, phrases, model_dir):
        if model_dir is None or not Path(model_dir).is_dir():
            raise ValueError("Provide the path to a downloaded MiniLM model directory with --model-dir.")
        if (Path(model_dir) / "onnx/model_quantized.onnx").is_file():
            from .minilm_cpu import QuantizedEncoder
            self.encoder = QuantizedEncoder(model_dir)
            self.matrix = self.encoder.encode(phrases)
            return
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(str(Path(model_dir).resolve()), device="cpu",
                                         local_files_only=True, trust_remote_code=False)
        self.matrix = self.model.encode(phrases, normalize_embeddings=True,
                                        convert_to_numpy=True, show_progress_bar=False)

    def similarities(self, phrase):
        if hasattr(self, "encoder"):
            return (self.matrix @ self.encoder.encode([phrase])[0]).tolist()
        vector = self.model.encode([phrase], normalize_embeddings=True,
                                   convert_to_numpy=True, show_progress_bar=False)[0]
        return (self.matrix @ vector).tolist()


@dataclass(frozen=True)
class Proposal:
    intent: str | None
    similarity: float | None
    margin: float | None
    reason: str


# Provisional, deliberately conservative retrieval thresholds. A similarity is
# not a calibrated confidence probability. Do not treat either as permission.
THRESHOLDS = {"fast": (0.31, 0.06), "lexical": (0.26, 0.055), "minilm": (0.55, 0.06)}


# Only compete when a live session has a verified referent. Generic file
# searches should not become mutations based on pronoun-heavy examples.
FOLLOWUPS = {
    "copy": ("keep a spare of this file in Work", "leave another version of it in Projects",
             "save an extra copy of it in Class", "I need a duplicate of it under College"),
    "move": ("file this in the Project folder", "relocate it into Work",
             "that file should go into Class", "put it away under School"),
    "abstain": ("what do you think of it", "tell me about this", "explain it to me"),
}


class IntentLab:
    def __init__(self, backend="lexical", model_dir=None, *, backend_factory=None, contextual=False):
        if backend not in THRESHOLDS:
            raise ValueError("Unknown backend.")
        self.backend_name = backend
        rows = reference_rows()
        if backend == "fast":
            from .fast_intents import EXAMPLES
            rows.extend((label, phrase) for label, phrases in EXAMPLES.items() for phrase in phrases)
        self.base_count = len(rows)
        if contextual:
            rows.extend((label, phrase) for label, phrases in FOLLOWUPS.items() for phrase in phrases)
        self.labels = [label for label, _ in rows]
        phrases = [normalize(phrase) for _, phrase in rows]
        if backend_factory is not None:
            self.backend = backend_factory(phrases)
        elif backend == "fast":
            from .fast_intents import FastBackend
            self.backend = FastBackend(phrases)
        elif backend == "lexical":
            self.backend = LexicalBackend(phrases)
        else:
            self.backend = MiniLMBackend(phrases, model_dir)

    def predict(self, text, *, followup=False):
        blocked = blocked_reason(text)
        if blocked:
            return Proposal(None, None, None, blocked)
        try:
            scores = self.backend.similarities(normalize(text))
            valid = len(scores) == len(self.labels) and all(
                math.isfinite(s) and -1.000001 <= s <= 1.000001 for s in scores)
        except (ValueError, TypeError, RuntimeError, OSError, ImportError):
            return Proposal(None, None, None, "similarity backend unavailable")
        if not valid:
            return Proposal(None, None, None, "invalid similarity scores")
        if not followup:
            scores = scores[:self.base_count]
        ranked = {}
        for label, score in zip(self.labels, scores):
            ranked.setdefault(label, []).append(score)
        # Average the two nearest references per class: no single coincidental
        # phrase wins by itself, and classes do not benefit from having more rows.
        ranking = sorted(((sum(sorted(values, reverse=True)[:2]) / 2, label)
                          for label, values in ranked.items()), reverse=True)
        (score, label), (second, _) = ranking[:2]
        margin = score - second
        minimum, separation = THRESHOLDS[self.backend_name]
        if label == "abstain":
            reason = "outside the experimental operation set or not an actionable request"
        elif score < minimum:
            reason = "weak similarity"
        elif margin < separation:
            reason = "ambiguous between intents"
        else:
            return Proposal(label, round(score, 4), round(margin, 4), "candidate only; no action taken")
        return Proposal(None, round(score, 4), round(margin, 4), reason)


def baseline(text):
    """Existing core regex intent parser, under the same lab preflight."""
    if blocked_reason(text):
        return None
    result = parse_intent(text, extended=True)
    return result["intent"] if result and result["intent"] in REFERENCES and result["intent"] != "abstain" else None


def _percentile(samples, percentile):
    return sorted(samples)[max(0, math.ceil(len(samples) * percentile) - 1)]


def _summarize(rows, field, timings):
    positive = [r for r in rows if r["expected"] is not None]
    negative = [r for r in rows if r["expected"] is None]
    return {
        "correct_intents": sum(r[field] == r["expected"] for r in positive),
        "positive_cases": len(positive),
        "wrong_intents": sum(r[field] is not None and r[field] != r["expected"] for r in positive),
        "abstained_positive": sum(r[field] is None for r in positive),
        "correct_abstentions": sum(r[field] is None for r in negative),
        "negative_cases": len(negative),
        "unwanted_candidates": sum(r[field] is not None for r in negative),
        "median_ms": round(median(timings), 3),
        "p95_ms": round(_percentile(timings, 0.95), 3),
    }


def benchmark(lab, *, details=False, fresh=False):
    rows, baseline_times, candidate_times = [], [], []
    for label, phrase in (FRESH_HOLDOUT if fresh else HOLDOUT):
        expected = None if label == "abstain" else label
        t = perf_counter()
        direct = baseline(phrase)
        baseline_times.append((perf_counter() - t) * 1000)
        # Model inference only happens on the candidate layer; simulate the
        # hybrid by keeping the existing regex result when it recognizes text.
        t = perf_counter()
        result = lab.predict(phrase) if direct is None else None
        candidate_times.append((perf_counter() - t) * 1000 + baseline_times[-1])
        hybrid = direct if direct is not None else result.intent
        rows.append({"phrase": phrase, "expected": expected, "regex": direct, "hybrid": hybrid,
                     "middle_layer_called": result is not None,
                     "reason": result.reason if result else "regex recognized"})
    data = {"backend": lab.backend_name, "reference_examples": lab.base_count,
            "held_out_cases": len(rows), "corpus": "fresh" if fresh else "development", "regex": _summarize(rows, "regex", baseline_times),
            "hybrid": _summarize(rows, "hybrid", candidate_times),
            "new_correct_intents": sum(r["regex"] is None and r["hybrid"] is not None
                                       and r["hybrid"] == r["expected"] for r in rows),
            "note": "Synthetic intent labels only, not the entire router or argument accuracy. No action executed. "
                    "Similarity thresholds are provisional; timings include classification only."}
    if details:
        data["cases"] = rows
    return data


def inspect(lab, text):
    direct = baseline(text)
    if direct:
        return {"intent": direct, "stage": "regex", "note": "Classification only; no action taken."}
    return {**asdict(lab.predict(text)), "stage": lab.backend_name,
            "note": "Classification only; no action taken. Uncertain requests would need clarification or Ollama."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=tuple(THRESHOLDS), default="lexical")
    parser.add_argument("--model-dir", type=Path, help="Existing local model directory for MiniLM")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", help="Classify one request without executing it")
    mode.add_argument("--interactive", action="store_true", help="Try natural language without executing any requests")
    parser.add_argument("--details", action="store_true", help="Include held-out cases in benchmark output")
    parser.add_argument("--fresh", action="store_true", help="Use the separate post-design evaluation corpus")
    args = parser.parse_args(argv)
    started = perf_counter()
    try:
        lab = IntentLab(args.backend, args.model_dir)
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        parser.exit(2, f"Intent lab unavailable ({type(exc).__name__}): {exc}\n"
                    "Install the optional backend and use an existing local model directory. No action taken.\n")
    startup = round((perf_counter() - started) * 1000, 3)
    if args.probe is not None:
        print(json.dumps(inspect(lab, args.probe), indent=2))
    elif args.interactive:
        print(f"VEYL intent lab ({args.backend}; read-only classification; load {startup} ms). Type quit to exit.")
        while True:
            try:
                text = input("you> ")
            except (EOFError, KeyboardInterrupt):
                break
            if text.strip().casefold() in {"quit", "exit"}:
                break
            print(json.dumps(inspect(lab, text), indent=2))
    else:
        print(json.dumps({"startup_ms": startup, **benchmark(lab, details=args.details, fresh=args.fresh)}, indent=2))


if __name__ == "__main__":
    main()
