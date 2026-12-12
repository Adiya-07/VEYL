"""Local single-file media transforms through fixed FFmpeg adapters."""
import math
import re
import subprocess
from pathlib import Path

from .editing import transform_file
from .path_policy import PathDenied

VIDEO = frozenset({"mp4", "mkv", "avi", "webm", "mov"})
AUDIO = frozenset({"mp3", "wav", "flac", "m4a"})
FORMATS = VIDEO | AUDIO
PAIRS = frozenset({(a, b) for a in VIDEO for b in FORMATS if a != b}
                  | {(a, b) for a in AUDIO for b in AUDIO if a != b})
MAX_BYTES = 128 * 1024 * 1024
MAX_SECONDS = 600
_DEMUX = {"mp4": "mov", "mov": "mov", "m4a": "mov", "mkv": "matroska",
          "webm": "matroska", "avi": "avi", "mp3": "mp3", "wav": "wav", "flac": "flac"}
_MUX = dict(_DEMUX, mp4="mp4", m4a="ipod", webm="webm")


def _run(args, timeout=90):
    try:
        import imageio_ffmpeg
        executable = imageio_ffmpeg.get_ffmpeg_exe()
        return subprocess.run([executable, "-hide_banner", "-nostdin", *args],
                              shell=False, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              timeout=timeout, check=False)
    except (ImportError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise PathDenied("FFmpeg unavailable or media operation timed out.") from exc


def _input(path, fmt):
    args = ["-protocol_whitelist", "file", "-f", _DEMUX[fmt], "-threads", "2"]
    if _DEMUX[fmt] == "mov":
        args += ["-enable_drefs", "0"]
    return [*args, "-i", str(path)]


def _probe(path, fmt):
    if path.stat().st_size > MAX_BYTES:
        raise PathDenied("Media exceeds the 128 MiB limit.")
    result = _run(_input(path, fmt), timeout=15)
    info = result.stderr.decode("utf-8", errors="replace")
    match = re.search(r"^  Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info, re.M)
    if not match:
        raise PathDenied("Media duration cannot be verified.")
    h, m, s = map(float, match.groups())
    duration = h * 3600 + m * 60 + s
    video = bool(re.search(r"^  Stream #.*: Video:", info, re.M))
    audio = bool(re.search(r"^  Stream #.*: Audio:", info, re.M))
    if not 0 < duration <= MAX_SECONDS or (fmt in VIDEO and not video) or (fmt in AUDIO and not audio):
        raise PathDenied("Media must have the required stream and be at most 10 minutes long.")
    return duration, video, audio


def _codec(fmt, quality):
    if fmt in AUDIO:
        codecs = {"mp3": ["-c:a", "libmp3lame", "-b:a", "128k"],
                  "m4a": ["-c:a", "aac", "-b:a", "128k"],
                  "wav": ["-c:a", "pcm_s16le"], "flac": ["-c:a", "flac"]}
        return ["-map", "0:a:0", "-vn", *codecs[fmt]]
    if fmt == "webm":
        video = ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(quality),
                 "-deadline", "realtime", "-cpu-used", "5"]
        audio = ["-c:a", "libopus", "-b:a", "96k"]
    elif fmt == "avi":
        video = ["-c:v", "mpeg4", "-q:v", str(max(2, min(31, quality // 3)))]
        audio = ["-c:a", "libmp3lame", "-b:a", "128k"]
    else:
        video = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(quality)]
        audio = ["-c:a", "aac", "-b:a", "128k"]
    return ["-map", "0:v:0", "-map", "0:a:0?", "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-pix_fmt", "yuv420p", *video, *audio]


def transform_media(source, target, pair, identity, *, start=None, end=None, quality=23, smaller=False):
    src, dst = pair
    if src not in FORMATS or dst not in FORMATS or (src in AUDIO and dst in VIDEO):
        raise PathDenied("Unsupported media conversion.")
    if Path(source).suffix.lower() != "." + src or Path(target).suffix.lower() != "." + dst:
        raise PathDenied("File extension must match the selected format.")
    if type(quality) is not int or not 18 <= quality <= 40:
        raise PathDenied("Choose video quality 18 to 40 (higher is smaller).")
    if (start is None) != (end is None):
        raise PathDenied("Supply both trim times.")
    if start is not None and (type(start) not in {int, float} or type(end) not in {int, float}
                              or not math.isfinite(start) or not math.isfinite(end)
                              or not 0 <= start < end <= MAX_SECONDS):
        raise PathDenied("Invalid trim range.")
    if identity[2] > MAX_BYTES:
        raise PathDenied("Media exceeds the 128 MiB limit.")
    expected = []

    def transform(snapshot, output):
        duration, _, audio = _probe(snapshot, src)
        if dst in AUDIO and not audio:
            raise PathDenied("No audio stream to export.")
        args = ["-v", "error", "-xerror", *_input(snapshot, src)]
        if start is not None:
            if end > duration + .05:
                raise PathDenied("Trim range exceeds media duration.")
            args += ["-ss", str(start), "-t", str(end - start)]
        expected.append(duration if start is None else end - start)
        args += [*_codec(dst, quality), "-sn", "-dn", "-map_metadata", "-1",
                 "-map_chapters", "-1", "-threads", "2", "-fs", str(MAX_BYTES),
                 "-f", _MUX[dst], "-n", str(output)]
        result = _run(args)
        if result.returncode or not output.is_file() or output.stat().st_size >= MAX_BYTES:
            raise PathDenied("FFmpeg could not produce a bounded output.")
        if smaller and output.stat().st_size >= identity[2]:
            raise PathDenied("Compression did not produce a smaller copy.")

    def validate(output):
        duration, _, _ = _probe(output, dst)
        if abs(duration - expected[0]) > max(.35, min(1.5, expected[0] * .02)):
            return False
        streams = ["-map", "0:v:0", "-map", "0:a:0?"] if dst in VIDEO else ["-map", "0:a:0"]
        result = _run(["-v", "error", "-xerror", *_input(output, dst), *streams, "-f", "null", "-"])
        return result.returncode == 0

    return transform_file(source, target, transform, validate, source_identity=identity)
