"""Bounded session-only OCR timings; no screenshots, text, queries or titles."""
from collections import deque
from statistics import median
from threading import Lock


class ScreenPerformance:
    def __init__(self):
        self._lock = Lock()
        self._samples = deque(maxlen=128)

    def record(self, capture_ms, prepare_ms, ocr_ms, pixels, skipped):
        with self._lock:
            self._samples.append((capture_ms, prepare_ms, ocr_ms, pixels, skipped))

    def reset(self):
        with self._lock:
            self._samples.clear()

    def describe(self):
        with self._lock:
            samples = list(self._samples)
        if not samples:
            return "Screen performance: no completed screen reads in this session. No capture made."
        ocr = [s[2] for s in samples if not s[4]]
        timing = f"{median(ocr):.1f} ms" if ocr else "n/a"
        return (f"Screen performance (last {len(samples)} completed reads, no content retained)\n"
                f"Uniform-image OCR skips: {sum(s[4] for s in samples)}\n"
                f"Median capture: {median(s[0] for s in samples):.1f} ms\n"
                f"Median preparation: {median(s[1] for s in samples):.1f} ms\n"
                f"Median OCR and matching: {timing}\n"
                f"Median OCR input pixels: {median(s[3] for s in samples):,.0f}\n"
                "Approval wait excluded. No screen was captured.")
