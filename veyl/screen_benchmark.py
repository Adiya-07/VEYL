"""Synthetic OCR benchmark; never captures the desktop or reads user content."""
import argparse
from dataclasses import replace
import json
from statistics import median
from time import perf_counter

from .screen_context import _encode_for_ocr, _ocr_setup, _recognize
from .screen_search import locate_texts


def synthetic_benchmark(setup, rounds=3):
    from PIL import Image, ImageDraw, ImageFont
    if type(rounds) is not int or not 1 <= rounds <= 5:
        raise ValueError("Use 1–5 benchmark rounds.")
    results = {}
    with Image.new("RGB", (1920, 1080), "#ededed") as image:
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=27)
        for row in range(19):
            y = 28 + row * 52
            draw.text((30, y), f"Save as   Settings   Document {row:02d}   Project report",
                      font=font, fill="#111111")
            draw.text((1020, y), f"Status: ready   User preferences   Sample {row:02d}",
                      font=font, fill="#111111")
        for label, bounds in (("full", (0, 0, 1920, 1080)), ("region", (0, 0, 960, 540))):
            samples = {1: [], 2: []}
            # Alternate thread order across rounds to reduce systematic warm-up bias.
            with image.crop(bounds) as crop:
                for round_index in range(rounds):
                    for threads in ((1, 2) if round_index % 2 == 0 else (2, 1)):
                        started = perf_counter()
                        png, size = _encode_for_ocr(crop)
                        raw = _recognize(png, replace(setup, threads=threads), structured=True)
                        matches = locate_texts(raw, ("Save as", "Settings"), size, bounds)
                        if not all(total for _, total in matches):
                            raise ValueError("Synthetic OCR fixture was not recognized; timing comparison unavailable.")
                        samples[threads].append(round((perf_counter() - started) * 1000, 1))
            results[label] = {"pixels": size[0] * size[1],
                              "one_thread_median_ms": round(median(samples[1]), 1),
                              "two_thread_median_ms": round(median(samples[2]), 1),
                              "one_thread_samples_ms": samples[1],
                              "two_thread_samples_ms": samples[2]}
    return {"rounds": rounds, "fixture": "generated text only; no desktop capture",
            "timings": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    try:
        print(json.dumps(synthetic_benchmark(_ocr_setup(), args.rounds), indent=2))
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Screen benchmark unavailable: {exc}\n")


if __name__ == "__main__":
    main()
