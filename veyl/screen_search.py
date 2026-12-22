"""Bounded region selection and literal matching of local OCR word boxes."""
from collections import defaultdict
from dataclasses import dataclass
import math
import re
import unicodedata

from .path_policy import PathDenied

MAX_TSV_BYTES = 512 * 1024
MAX_TSV_ROWS = 8192
MAX_WORDS = 4096
MAX_MATCHES = 20
TSV_HEADER = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
              "left\ttop\twidth\theight\tconf\ttext")


@dataclass(frozen=True)
class ScreenRegion:
    kind: str = "full"
    rectangle: tuple[int, int, int, int] | None = None

    def __post_init__(self):
        if self.kind == "region":
            box = self.rectangle
            if (not isinstance(box, tuple) or len(box) != 4
                    or any(type(n) is not int or not 0 <= n <= 16000 for n in box)
                    or min(box[2:]) < 16):
                raise PathDenied("Use region x,y,width,height with nonnegative coordinates and dimensions of 16–16000 pixels.")
        elif self.kind not in {"full", "top", "bottom", "left", "right", "center"} or self.rectangle is not None:
            raise PathDenied("Unknown screen region.")

    def describe(self):
        if self.rectangle is not None:
            return "region " + ",".join(map(str, self.rectangle))
        return {"full": "whole primary display", "center": "center of primary display"}.get(
            self.kind, f"{self.kind} half of primary display")

    def bounds(self, size):
        w, h = size
        if w <= 0 or h <= 0:
            raise PathDenied("Invalid primary display dimensions.")
        if self.rectangle is not None:
            x, y, width, height = self.rectangle
            box = x, y, x + width, y + height
        else:
            box = {
                "full": (0, 0, w, h),
                "left": (0, 0, w // 2, h),
                "right": (w // 2, 0, w, h),
                "top": (0, 0, w, h // 2),
                "bottom": (0, h // 2, w, h),
                "center": (w // 4, h // 4, w - w // 4, h - h // 4),
            }[self.kind]
        x1, y1, x2, y2 = box
        if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
            raise PathDenied("Selected region is outside the primary display; no OCR performed.")
        return box


def _controls(text):
    return any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in text)


def _token(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    # Allow punctuation around a word, but not substring or fuzzy matches.
    while text and unicodedata.category(text[0]).startswith("P"):
        text = text[1:]
    while text and unicodedata.category(text[-1]).startswith("P"):
        text = text[:-1]
    return text


def query_tokens(query):
    if not isinstance(query, str) or len(query) > 120 or _controls(query):
        raise PathDenied("Search text must be a short literal phrase (up to 120 characters).")
    words = tuple(_token(word) for word in query.split())
    if not words or len(words) > 12 or not all(words):
        raise PathDenied("Search text must contain 1–12 words.")
    return words


@dataclass(frozen=True)
class Word:
    number: int
    text: str
    box: tuple[int, int, int, int]
    confidence: float


@dataclass(frozen=True)
class ScreenMatch:
    box: tuple[int, int, int, int]
    confidence: float


def _parse_words(raw, size):
    if len(raw.encode("utf-8")) > MAX_TSV_BYTES:
        raise PathDenied("OCR output exceeds the safety limit.")
    rows = raw.splitlines()
    if not rows or rows[0] != TSV_HEADER or len(rows) > MAX_TSV_ROWS:
        raise PathDenied("Invalid or oversized OCR location data.")
    w, h = size
    lines = defaultdict(dict)
    count = 0
    for row in rows[1:]:
        cols = row.split("\t")
        if len(cols) != 12 or cols[0] not in {"1", "2", "3", "4", "5"}:
            raise PathDenied("Invalid OCR location data.")
        if cols[0] != "5":
            continue
        try:
            page, block, paragraph, line, number, x, y, width, height = map(int, cols[1:10])
            confidence = float(cols[10])
            word = cols[11]
            if (page != 1 or min(block, paragraph, line, number) < 1
                    or not (0 <= x < x + width <= w and 0 <= y < y + height <= h)
                    or not math.isfinite(confidence) or not 0 <= confidence <= 100
                    or len(word) > 256 or not word or _controls(word)):
                raise ValueError
            key = (block, paragraph, line)
            if number in lines[key]:
                raise ValueError
            lines[key][number] = Word(number, _token(word), (x, y, x + width, y + height), confidence)
        except ValueError as exc:
            raise PathDenied("Invalid OCR word location data.") from exc
        count += 1
        if count > MAX_WORDS:
            raise PathDenied("Too many OCR words; select a smaller region.")
    return lines


def locate_texts(raw, queries, processed_size, crop):
    """Parse OCR once, then match up to five literal queries in one pass."""
    if not 1 <= len(queries) <= 5:
        raise PathDenied("Search for 1–5 phrases at a time.")
    targets = [query_tokens(query) for query in queries]
    by_first = defaultdict(list)
    for index, target in enumerate(targets):
        by_first[target[0]].append((index, target))
    px, py, right, bottom = crop
    crop_width, crop_height = right - px, bottom - py
    w, h = processed_size
    if min(w, h, crop_width, crop_height) <= 0:
        raise PathDenied("Invalid OCR location dimensions.")
    matches = [[] for _ in targets]
    totals = [0 for _ in targets]
    for _, line in sorted(_parse_words(raw, processed_size).items()):
        words = sorted(line.values(), key=lambda word: word.number)
        for start, first in enumerate(words):
            for index, target in by_first.get(first.text, ()):
                group = words[start:start + len(target)]
                if (tuple(word.text for word in group) != target
                        or any(word.number != first.number + offset for offset, word in enumerate(group))):
                    continue
                totals[index] += 1
                if len(matches[index]) >= MAX_MATCHES:
                    continue
                left = min(word.box[0] for word in group)
                top = min(word.box[1] for word in group)
                x2 = max(word.box[2] for word in group)
                y2 = max(word.box[3] for word in group)
                box = (px + left * crop_width // w, py + top * crop_height // h,
                       px + (x2 * crop_width + w - 1) // w,
                       py + (y2 * crop_height + h - 1) // h)
                matches[index].append(ScreenMatch(box, min(word.confidence for word in group)))
    return list(zip(matches, totals))


def locate_text(raw, query, processed_size, crop):
    """Single-phrase API, retaining the original result shape."""
    return locate_texts(raw, (query,), processed_size, crop)[0]
