"""Запуск ffmpeg в фоне (QProcess) и конвейер «сжатие → разбиение → проверка»."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Signal

from . import ffmpeg_tools as ft


class FFmpegRunner(QObject):
    """Обёртка над QProcess: читает прогресс ffmpeg (-progress pipe:1)."""

    progress = Signal(float, float)     # обработано секунд, скорость (x)
    log = Signal(str)
    done = Signal(bool, str)            # успех, текст ошибки

    def __init__(self, parent=None):
        super().__init__(parent)
        self.proc: QProcess | None = None
        self._buf = b""
        self._err_tail: list[str] = []
        self._killed = False

    def start(self, cmd: list[str]):
        self._buf = b""
        self._err_tail = []
        self._killed = False
        p = QProcess(self)
        p.setProgram(cmd[0])
        p.setArguments(cmd[1:])
        p.readyReadStandardOutput.connect(self._read_out)
        p.readyReadStandardError.connect(self._read_err)
        p.finished.connect(self._finished)
        p.errorOccurred.connect(self._error)
        self.proc = p
        self.log.emit("> " + " ".join(f'"{a}"' if " " in a else a for a in cmd))
        p.start()

    def kill(self):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            self._killed = True
            self.proc.kill()
            self.proc.waitForFinished(3000)

    def running(self) -> bool:
        return bool(self.proc and self.proc.state() != QProcess.NotRunning)

    def _read_out(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        *lines, self._buf = self._buf.split(b"\n")
        t = None
        speed = 0.0
        for raw in lines:
            line = raw.decode("utf-8", "replace").strip()
            k, _, v = line.partition("=")
            if k in ("out_time_us", "out_time_ms") and v.lstrip("-").isdigit():
                t = int(v) / 1_000_000
            elif k == "speed":
                try:
                    speed = float(v.rstrip("x"))
                except ValueError:
                    pass
        if t is not None and t >= 0:
            self.progress.emit(t, speed)

    def _read_err(self):
        text = bytes(self.proc.readAllStandardError()).decode("utf-8", "replace")
        for line in text.splitlines():
            line = line.strip()
            if line:
                self._err_tail = (self._err_tail + [line])[-15:]
                self.log.emit(line)

    def _error(self, err):
        if err == QProcess.FailedToStart:
            self.done.emit(False, "Не удалось запустить ffmpeg")

    def _finished(self, code, status):
        if self._killed:
            self.done.emit(False, "Отменено")
        elif status == QProcess.NormalExit and code == 0:
            self.done.emit(True, "")
        else:
            self.done.emit(False, "\n".join(self._err_tail[-5:]) or f"ffmpeg завершился с кодом {code}")


# --------------------------------------------------------------------------- #
@dataclass
class JobConfig:
    ffmpeg: str
    ffprobe: str
    src: ft.MediaInfo
    out_dir: str
    stem: str
    compress: bool
    enc_key: str = "x265"
    quality: int = 23
    preset: str = "medium"
    scale_h: int = 0
    audio_key: str = "aac160"
    rate_mode: str = "quality"    # quality | percent
    percent: float = 60           # для rate_mode=percent: размер результата в % от исходного
    deinterlace: bool = False
    keep_compressed: bool = False
    mode: str = "size"            # none | time | size | equal
    seg_len: float = 1500         # для mode=time, секунды
    size_limit: float = 2 * 1024 ** 3   # для mode=size, байты
    margin_pct: float = 10
    parts: int = 2                # для mode=equal

    @property
    def compressed_path(self) -> str:
        return str(Path(self.out_dir) / f"{self.stem}_compressed.mp4")


class Pipeline(QObject):
    log = Signal(str)
    progress = Signal(int, str)       # проценты, подпись
    finished = Signal(bool, str)      # успех, итог

    MAX_SIZE_RETRIES = 3

    def __init__(self, cfg: JobConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.runner = FFmpegRunner(self)
        self.runner.log.connect(self.log)
        self._stage = ""
        self._stage_total = 1.0
        self._stage_from, self._stage_to = 0, 100
        self._stage_t0 = 0.0
        self._outputs: list[str] = []
        self._work: ft.MediaInfo | None = None
        self._cuts: list[float] = []
        self._nparts = 1
        self._next = None
        self._attempt = 0
        self._split_started = 0.0
        self._cancelled = False
        self._from_compressed = False
        self._notes: list[str] = []
        self.runner.progress.connect(self._on_progress)
        self.runner.done.connect(lambda ok, err: self._next and self._next(ok, err))

    # ------------------------------------------------------------------ public
    def start(self):
        if self.cfg.compress:
            self._run_compress()
        else:
            self._prepare_split(self.cfg.src)

    def cancel(self):
        self._cancelled = True
        self.runner.kill()

    # ------------------------------------------------------------------ stages
    def _begin(self, name: str, total: float, p_from: int, p_to: int):
        self._stage = name
        self._stage_total = max(total, 0.001)
        self._stage_from, self._stage_to = p_from, p_to
        self._stage_t0 = time.monotonic()
        self.progress.emit(p_from, name + "…")

    def _run_compress(self):
        c = self.cfg
        enc = ft.ENCODERS_BY_KEY[c.enc_key]
        dst = c.compressed_path
        self._outputs = [dst]
        kbps = ft.target_video_kbps(c.src, c.percent, c.audio_key) if c.rate_mode == "percent" else 0
        how = (f"целевой размер {c.percent:g} % от исходного (видео {kbps} кбит/с)" if kbps
               else f"качество {c.quality}")
        self.log.emit(f"== Сжатие: {enc.title}, {how}, пресет {c.preset}"
                      + (", деинтерлейс" if c.deinterlace else ""))
        p_to = 100 if c.mode == "none" else 96
        self._begin("Сжатие", c.src.duration, 0, p_to)
        self._connect_done(self._after_compress)
        self.runner.start(ft.compress_cmd(c.ffmpeg, c.src.path, dst, enc, c.quality, c.preset,
                                          c.scale_h, c.src.height, c.audio_key,
                                          kbps=kbps, deinterlace=c.deinterlace))

    def _after_compress(self, ok: bool, err: str):
        if not ok:
            return self._fail(err)
        try:
            info = ft.probe(self.cfg.ffprobe, self.cfg.compressed_path)
        except Exception as e:  # noqa: BLE001
            return self._fail(f"Не удалось прочитать сжатый файл: {e}")
        self.log.emit(f"== Сжатый файл: {ft.fmt_size(info.size)} "
                      f"(было {ft.fmt_size(self.cfg.src.size)}), "
                      f"битрейт {info.bitrate // 1000} кбит/с")
        if info.size >= self.cfg.src.size * 0.97:
            msg = (f"Сжатие не уменьшило файл ({ft.fmt_size(info.size)} против "
                   f"{ft.fmt_size(self.cfg.src.size)}). Сжатый файл удалён, исходник разрезан "
                   "без перекодирования. Чтобы файл стал меньше, выберите режим «Размер: % от "
                   "исходного» или увеличьте число качества.")
            self.log.emit("!! " + msg)
            self._notes.append(msg)
            self._remove([self.cfg.compressed_path])
            if self.cfg.mode == "none":
                return self._fail(msg)
            return self._prepare_split(self.cfg.src)
        self._from_compressed = True
        self._prepare_split(info)

    def _prepare_split(self, info: ft.MediaInfo):
        c = self.cfg
        self._work = info
        if c.mode == "time":
            self._cuts = ft.cuts_by_length(info.duration, c.seg_len)
        elif c.mode == "equal":
            self._cuts = ft.cuts_equal(info.duration, c.parts)
        elif c.mode == "size":
            self._nparts = ft.parts_for_size(info.duration, info.bitrate, c.size_limit, c.margin_pct)
            self._cuts = ft.cuts_equal(info.duration, self._nparts)
        else:
            self._cuts = []

        if not self._cuts:
            if self._from_compressed:
                return self._success([c.compressed_path], "Разбивать не потребовалось.")
            return self._fail("Разбивать нечего: файл уже укладывается в одну часть.")
        self._run_split()

    def _run_split(self):
        c, info = self.cfg, self._work
        ext = ".mp4" if self._from_compressed else (info.ext or ".mp4")
        pattern = str(Path(c.out_dir) / (ft.escape_pattern(c.stem) + "_part%02d" + ext))
        self._part_ext = ext
        self._outputs = self._expected_parts(len(self._cuts) + 1, ext)
        self.log.emit(f"== Разбиение на {ft.plural(len(self._cuts) + 1, 'часть', 'части', 'частей')} без перекодирования, "
                      f"разрезы: " + ", ".join(ft.fmt_time(t) for t in self._cuts))
        p_from = 96 if self._from_compressed else 0
        self._begin("Разбиение", info.duration, p_from, 100)
        self._split_started = time.time() - 2
        self._connect_done(self._after_split)
        self.runner.start(ft.split_cmd(c.ffmpeg, info.path, pattern, self._cuts))

    def _expected_parts(self, n: int, ext: str) -> list[str]:
        return [str(Path(self.cfg.out_dir) / f"{self.cfg.stem}_part{k:02d}{ext}") for k in range(1, n + 3)]

    def _after_split(self, ok: bool, err: str):
        if not ok:
            return self._fail(err)
        c = self.cfg
        parts = [p for p in self._outputs
                 if os.path.isfile(p) and os.path.getmtime(p) >= self._split_started]
        if not parts:
            return self._fail("ffmpeg не создал ни одной части")

        if c.mode == "size":
            biggest = max(os.path.getsize(p) for p in parts)
            if biggest > c.size_limit:
                self._attempt += 1
                if self._attempt <= self.MAX_SIZE_RETRIES:
                    target = c.size_limit * (1 - c.margin_pct / 100)
                    self._nparts = max(self._nparts + 1,
                                       math.ceil(self._nparts * biggest / target))
                    self.log.emit(f"!! Самая большая часть {ft.fmt_size(biggest)} превышает лимит — "
                                  f"переразбиваю на {self._nparts} частей, попытка {self._attempt}")
                    self._remove(parts)
                    self._cuts = ft.cuts_equal(self._work.duration, self._nparts)
                    return self._run_split()
                self.log.emit("!! Не удалось уложиться в лимит — увеличьте запас.")

        note = ""
        if self._from_compressed and not c.keep_compressed:
            self._remove([c.compressed_path])
        elif self._from_compressed:
            note = f"Сжатый файл целиком: {c.compressed_path}"
        self._success(parts, note)

    # ------------------------------------------------------------------ helpers
    def _connect_done(self, slot):
        self._next = slot

    def _on_progress(self, t: float, speed: float):
        frac = min(1.0, t / self._stage_total)
        pct = int(self._stage_from + (self._stage_to - self._stage_from) * frac)
        elapsed = time.monotonic() - self._stage_t0
        text = f"{self._stage}: {frac * 100:.1f} %"
        if speed:
            text += f" · скорость {speed:.2f}x"
        if frac > 0.005 and elapsed > 3:
            left = elapsed * (1 - frac) / frac
            text += f" · осталось ≈ {ft.fmt_dur_words(left)}"
        self.progress.emit(pct, text)

    def _remove(self, paths):
        for p in paths:
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError as e:
                self.log.emit(f"Не удалось удалить {p}: {e}")

    def _fail(self, err: str):
        if self._cancelled:
            junk = list(self._outputs)
            if self.cfg.compress and not self.cfg.keep_compressed:
                junk.append(self.cfg.compressed_path)
            self._remove(junk)
            self.finished.emit(False, "Отменено. Незавершённые файлы удалены.")
        else:
            self.finished.emit(False, "Ошибка: " + err)

    def _success(self, files: list[str], note: str = ""):
        lines = ["Готово!"]
        total = 0
        for f in files:
            sz = os.path.getsize(f)
            total += sz
            lines.append(f"  {Path(f).name} — {ft.fmt_size(sz)}")
        if len(files) > 1:
            lines.append(f"Всего: {ft.plural(len(files), 'файл', 'файла', 'файлов')}, {ft.fmt_size(total)}")
        src = self.cfg.src.size
        if total and src:
            lines.append(f"Исходный файл: {ft.fmt_size(src)} → результат {ft.fmt_size(total)} "
                         f"({total / src * 100:.0f} %)")
        for n in self._notes + ([note] if note else []):
            lines.append(n)
        self.progress.emit(100, "Готово")
        self.finished.emit(True, "\n".join(lines))
