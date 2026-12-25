"""Работа с ffmpeg / ffprobe: поиск программ, информация о файле,
сборка команд сжатия и разбиения, расчёт точек разреза."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW


# --------------------------------------------------------------------------- #
#  Поиск ffmpeg
# --------------------------------------------------------------------------- #
def find_tool(name: str, custom_dir: str | None = None) -> str | None:
    """Ищет ffmpeg/ffprobe: в указанной папке, в папке программы, в PATH."""
    exe = name + (".exe" if sys.platform == "win32" else "")
    candidates = []
    if custom_dir:
        candidates += [Path(custom_dir) / exe, Path(custom_dir) / "bin" / exe]
    candidates += [APP_DIR / "ffmpeg" / "bin" / exe, APP_DIR / "ffmpeg" / exe, APP_DIR / exe]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which(name)


def run_quiet(args: list[str], timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=_NO_WINDOW,
    )


def available_encoders(ffmpeg: str) -> set[str]:
    try:
        out = run_quiet([ffmpeg, "-hide_banner", "-encoders"]).stdout
    except Exception:
        return set()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6:
            names.add(parts[1])
    return names


# --------------------------------------------------------------------------- #
#  Информация о файле
# --------------------------------------------------------------------------- #
@dataclass
class MediaInfo:
    path: str
    duration: float = 0.0          # секунды
    size: int = 0                  # байты
    bitrate: int = 0               # бит/с (общий)
    width: int = 0
    height: int = 0
    fps: float = 0.0
    vcodec: str = ""
    acodec: str = ""
    audio_streams: int = 0
    field_order: str = ""          # progressive / tt / bb / tb / bt / unknown
    vbitrate: int = 0              # бит/с, только видео
    abitrate: int = 0              # бит/с, все звуковые дорожки вместе

    @property
    def interlaced(self) -> bool:
        return self.field_order in ("tt", "bb", "tb", "bt")

    @property
    def ext(self) -> str:
        return Path(self.path).suffix.lower()


def probe(ffprobe: str, path: str) -> MediaInfo:
    res = run_quiet([ffprobe, "-v", "error", "-print_format", "json",
                     "-show_format", "-show_streams", path])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "ffprobe не смог прочитать файл")
    data = json.loads(res.stdout or "{}")
    fmt = data.get("format", {})
    info = MediaInfo(path=path)
    info.duration = float(fmt.get("duration") or 0)
    info.size = int(fmt.get("size") or os.path.getsize(path))
    info.bitrate = int(fmt.get("bit_rate") or 0)
    if not info.bitrate and info.duration:
        info.bitrate = int(info.size * 8 / info.duration)
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info.vcodec \
                and not s.get("disposition", {}).get("attached_pic"):
            info.vcodec = s.get("codec_name", "")
            info.field_order = s.get("field_order", "") or ""
            info.vbitrate = int(s.get("bit_rate") or 0)
            info.width = int(s.get("width") or 0)
            info.height = int(s.get("height") or 0)
            fr = s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/1"
            try:
                n, d = fr.split("/")
                info.fps = float(n) / float(d) if float(d) else 0.0
            except ValueError:
                pass
        elif s.get("codec_type") == "audio":
            info.audio_streams += 1
            info.abitrate += int(s.get("bit_rate") or 0) or 192_000
            if not info.acodec:
                info.acodec = s.get("codec_name", "")
    if not info.vbitrate:   # в .ts битрейт потоков обычно не записан
        info.vbitrate = max(int(info.bitrate * 0.5), info.bitrate - info.abitrate)
    return info


# --------------------------------------------------------------------------- #
#  Кодеки для сжатия
# --------------------------------------------------------------------------- #
@dataclass
class Encoder:
    key: str
    title: str
    ffname: str
    q_default: int
    q_min: int
    q_max: int
    presets: list[str]
    preset_default: str
    hint: str = ""
    container: str = ".mp4"
    extra: list[str] = field(default_factory=list)

    def args(self, q: int, preset: str, kbps: int = 0) -> list[str]:
        """q — качество (CRF/CQ/QP); если kbps > 0 — режим целевого битрейта."""
        mx, buf = f"{int(kbps * 1.6)}k", f"{int(kbps * 2)}k"
        if self.key in ("x265", "x264"):
            a = ["-c:v", self.ffname, "-preset", preset]
            a += ["-b:v", f"{kbps}k", "-maxrate", mx, "-bufsize", buf] if kbps else ["-crf", str(q)]
            if self.key == "x265":
                a += ["-x265-params", "log-level=error"]
        elif self.key == "nvenc":
            a = ["-c:v", self.ffname, "-preset", preset, "-tune", "hq", "-rc", "vbr",
                 "-multipass", "fullres", "-spatial-aq", "1", "-temporal-aq", "1",
                 "-rc-lookahead", "32", "-bf", "3"]
            a += ["-b:v", f"{kbps}k", "-maxrate", mx, "-bufsize", buf] if kbps \
                else ["-cq", str(q), "-b:v", "0"]
        elif self.key == "amf":
            a = ["-c:v", self.ffname, "-quality", preset]
            a += ["-rc", "vbr_peak", "-b:v", f"{kbps}k", "-maxrate", mx, "-bufsize", buf] if kbps \
                else ["-rc", "cqp", "-qp_i", str(q), "-qp_p", str(min(q + 2, 51))]
        elif self.key == "qsv":
            a = ["-c:v", self.ffname, "-preset", preset]
            a += ["-b:v", f"{kbps}k", "-maxrate", mx, "-bufsize", buf] if kbps \
                else ["-global_quality", str(q)]
        else:
            raise ValueError(self.key)
        if self.ffname != "libx264":
            a += ["-tag:v", "hvc1"]          # чтобы H.265 в mp4 открывался везде
        a += ["-pix_fmt", "yuv420p"]
        return a + self.extra


_X_PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"]

ENCODERS: list[Encoder] = [
    Encoder("x265", "H.265 — процессор (x265), лучшее качество", "libx265",
            23, 14, 36, _X_PRESETS, "medium",
            "CRF: 20–22 почти без потерь, 23–24 оптимально, 26–28 сильнее сжатие"),
    Encoder("nvenc", "H.265 — видеокарта NVIDIA (NVENC), быстро", "hevc_nvenc",
            26, 15, 40, ["p1", "p2", "p3", "p4", "p5", "p6", "p7"], "p5",
            "CQ: 22–24 высокое качество, 26 оптимально, 28–30 сильнее сжатие"),
    Encoder("amf", "H.265 — видеокарта AMD (AMF), быстро", "hevc_amf",
            24, 15, 40, ["speed", "balanced", "quality"], "quality",
            "QP: 20–22 высокое качество, 24 оптимально, 27–30 сильнее сжатие"),
    Encoder("qsv", "H.265 — графика Intel (Quick Sync), быстро", "hevc_qsv",
            25, 15, 40, ["veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"], "medium",
            "Качество: 21–23 высокое, 25 оптимально, 28–30 сильнее сжатие"),
    Encoder("x264", "H.264 — процессор (x264), максимальная совместимость", "libx264",
            21, 14, 34, _X_PRESETS, "medium",
            "CRF: 18–20 почти без потерь, 21–23 оптимально, 25–27 сильнее сжатие"),
]
ENCODERS_BY_KEY = {e.key: e for e in ENCODERS}

AUDIO_MODES = [
    ("aac160", "AAC 160 кбит/с", ["-c:a", "aac", "-b:a", "160k"]),
    ("aac128", "AAC 128 кбит/с", ["-c:a", "aac", "-b:a", "128k"]),
    ("aac192", "AAC 192 кбит/с", ["-c:a", "aac", "-b:a", "192k"]),
    ("copy", "Копировать без изменений", ["-c:a", "copy"]),
]
AUDIO_BY_KEY = {k: a for k, _, a in AUDIO_MODES}
AUDIO_KBPS = {"aac160": 160, "aac128": 128, "aac192": 192, "copy": 0}


def target_video_kbps(info: "MediaInfo", percent: float, audio_key: str) -> int:
    """Битрейт видео (кбит/с), чтобы весь файл стал ≈ percent % от исходного."""
    if info.duration <= 0:
        return 0
    total = info.size * percent / 100 * 8 / info.duration / 1000          # кбит/с на всё
    akbps = AUDIO_KBPS.get(audio_key, 160) * max(1, info.audio_streams) \
        if audio_key != "copy" else info.abitrate / 1000
    return max(150, int(total - akbps - 30))                              # 30 — контейнер

SCALES = [(0, "Как в исходнике"), (2160, "4K (2160p)"), (1440, "1440p"),
          (1080, "1080p"), (720, "720p"), (480, "480p")]


PROGRESS_ARGS = ["-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                 "-progress", "pipe:1", "-nostats"]


def compress_cmd(ffmpeg: str, src: str, dst: str, enc: Encoder, q: int, preset: str,
                 scale_h: int, src_height: int, audio_key: str,
                 start: float | None = None, length: float | None = None,
                 kbps: int = 0, deinterlace: bool = False) -> list[str]:
    cmd = [ffmpeg, *PROGRESS_ARGS]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", src]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-map", "0:v:0", "-map", "0:a?"]
    vf = []
    if deinterlace:
        vf.append("bwdif=mode=send_frame:deint=all")
    if scale_h and src_height and src_height > scale_h:
        vf.append(f"scale=-2:{scale_h}")
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += enc.args(q, preset, kbps)
    cmd += AUDIO_BY_KEY.get(audio_key, AUDIO_BY_KEY["aac160"])
    cmd += ["-map_metadata", "0", dst]
    return cmd


def split_cmd(ffmpeg: str, src: str, out_pattern: str, cut_times: list[float]) -> list[str]:
    times = ",".join(f"{t:.3f}" for t in cut_times)
    return [ffmpeg, *PROGRESS_ARGS, "-i", src,
            "-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-ignore_unknown",
            "-c", "copy", "-f", "segment", "-segment_times", times,
            "-segment_start_number", "1", "-reset_timestamps", "1",
            "-avoid_negative_ts", "make_zero", out_pattern]


# --------------------------------------------------------------------------- #
#  Расчёт точек разреза
# --------------------------------------------------------------------------- #
def cuts_by_length(duration: float, seg: float, merge_tail: bool = True) -> list[float]:
    """Точки разреза через каждые seg секунд. Слишком короткий хвост
    (меньше 10 % части и не длиннее 30 с) присоединяется к последней части."""
    if seg <= 0 or duration <= seg:
        return []
    cuts, t = [], seg
    while t < duration - 0.5:
        cuts.append(t)
        t += seg
    if merge_tail and cuts:
        tail = duration - cuts[-1]
        if tail < min(seg * 0.1, 30):
            cuts.pop()
    return cuts


def cuts_equal(duration: float, parts: int) -> list[float]:
    if parts <= 1 or duration <= 0:
        return []
    return [duration * k / parts for k in range(1, parts)]


def seg_len_for_size(limit_bytes: float, margin_pct: float, bitrate: int) -> float:
    """Длина части (с), чтобы при данном битрейте размер был limit*(1-margin)."""
    if bitrate <= 0:
        return 0
    eff = limit_bytes * (1 - margin_pct / 100.0)
    return eff * 8 / bitrate


def parts_for_size(duration: float, bitrate: int, limit_bytes: float, margin_pct: float) -> int:
    """Минимальное число равных частей, чтобы каждая была не больше limit*(1-margin)."""
    seg = seg_len_for_size(limit_bytes, margin_pct, bitrate)
    if seg <= 0:
        return 1
    return max(1, math.ceil(duration / seg - 1e-9))


def escape_pattern(s: str) -> str:
    return s.replace("%", "%%")


# --------------------------------------------------------------------------- #
#  Форматирование
# --------------------------------------------------------------------------- #
def fmt_time(sec: float) -> str:
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(b: float) -> str:
    gb = b / 1024 ** 3
    if gb >= 1:
        return f"{gb:.2f} ГБ"
    return f"{b / 1024 ** 2:.0f} МБ"


def fmt_dur_words(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h} ч {m} мин"
    if m:
        return f"{m} мин {s} с"
    return f"{s} с"


def plural(n: int, one: str, few: str, many: str) -> str:
    """plural(5, 'часть', 'части', 'частей') -> '5 частей'"""
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        w = one
    elif 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        w = few
    else:
        w = many
    return f"{n} {w}"
