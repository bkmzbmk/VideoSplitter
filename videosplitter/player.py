"""Простой видеоплеер на QtMultimedia с отметками точек разреза на шкале."""

from __future__ import annotations

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QSlider, QStyle,
                               QStyleOptionSlider, QToolButton, QVBoxLayout,
                               QWidget)

from .ffmpeg_tools import fmt_time


class MarkerSlider(QSlider):
    """Шкала позиции: клик переходит в точку, рисует отметки разрезов."""

    jumped = Signal(int)

    def __init__(self):
        super().__init__(Qt.Horizontal)
        self._markers: list[float] = []   # доли 0..1
        self.setMinimumHeight(22)

    def set_markers(self, fractions: list[float]):
        self._markers = [f for f in fractions if 0 < f < 1]
        self.update()

    def _groove_rect(self):
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        return self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.maximum() > 0:
            g = self._groove_rect()
            x = ev.position().x() - g.left()
            val = int(self.minimum() + (self.maximum() - self.minimum()) * x / max(1, g.width()))
            val = max(self.minimum(), min(self.maximum(), val))
            self.setValue(val)
            self.jumped.emit(val)
        super().mousePressEvent(ev)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if not self._markers:
            return
        g = self._groove_rect()
        p = QPainter(self)
        p.setPen(QPen(QColor(230, 70, 50), 2))
        for f in self._markers:
            x = int(g.left() + f * g.width())
            p.drawLine(x, 1, x, self.height() - 2)
        p.end()


class PlayerWidget(QWidget):
    position_changed = Signal(float)   # секунды

    def __init__(self, parent=None):
        super().__init__(parent)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(0.7)

        self.video = QVideoWidget(self)
        self.video.setMinimumSize(480, 270)
        self.video.setStyleSheet("background:#000;")
        self.player.setVideoOutput(self.video)

        def btn(icon, tip, slot):
            b = QToolButton()
            b.setIcon(self.style().standardIcon(icon))
            b.setToolTip(tip)
            b.setAutoRaise(True)
            b.clicked.connect(slot)
            return b

        self.btn_play = btn(QStyle.SP_MediaPlay, "Воспроизвести / пауза (пробел)", self.toggle)
        self.btn_stop = btn(QStyle.SP_MediaStop, "Стоп", self.stop)
        self.btn_back = btn(QStyle.SP_MediaSeekBackward, "Назад 10 с", lambda: self.skip(-10))
        self.btn_fwd = btn(QStyle.SP_MediaSeekForward, "Вперёд 10 с", lambda: self.skip(10))
        self.btn_mute = btn(QStyle.SP_MediaVolume, "Звук вкл/выкл", self.toggle_mute)

        self.slider = MarkerSlider()
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self._seek)
        self.slider.jumped.connect(self._seek)

        self.lbl_time = QLabel("0:00 / 0:00")
        self.lbl_time.setMinimumWidth(120)
        self.lbl_time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, 100)
        self.vol.setValue(70)
        self.vol.setFixedWidth(90)
        self.vol.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))

        controls = QHBoxLayout()
        for w in (self.btn_play, self.btn_stop, self.btn_back, self.btn_fwd):
            controls.addWidget(w)
        controls.addWidget(self.slider, 1)
        controls.addWidget(self.lbl_time)
        controls.addWidget(self.btn_mute)
        controls.addWidget(self.vol)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.video, 1)
        lay.addLayout(controls)

        self.player.positionChanged.connect(self._on_pos)
        self.player.durationChanged.connect(self._on_dur)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.errorOccurred.connect(self._on_error)
        self.error_text = ""

    # ---------------------------------------------------------------- API
    def load(self, path: str):
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(path))

    def unload(self):
        self.player.stop()
        self.player.setSource(QUrl())

    def position_sec(self) -> float:
        return self.player.position() / 1000.0

    def set_markers(self, cut_times: list[float], duration: float):
        self.slider.set_markers([t / duration for t in cut_times] if duration > 0 else [])

    def toggle(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def stop(self):
        self.player.stop()

    def pause(self):
        self.player.pause()

    def skip(self, sec: float):
        self.player.setPosition(max(0, self.player.position() + int(sec * 1000)))

    def toggle_mute(self):
        m = not self.audio.isMuted()
        self.audio.setMuted(m)
        self.btn_mute.setIcon(self.style().standardIcon(
            QStyle.SP_MediaVolumeMuted if m else QStyle.SP_MediaVolume))

    # ------------------------------------------------------------ private
    def _seek(self, ms: int):
        self.player.setPosition(ms)

    def _on_pos(self, ms: int):
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        self.lbl_time.setText(f"{fmt_time(ms / 1000)} / {fmt_time(self.player.duration() / 1000)}")
        self.position_changed.emit(ms / 1000)

    def _on_dur(self, ms: int):
        self.slider.setRange(0, ms)
        self._on_pos(self.player.position())

    def _on_state(self, st):
        self.btn_play.setIcon(self.style().standardIcon(
            QStyle.SP_MediaPause if st == QMediaPlayer.PlayingState else QStyle.SP_MediaPlay))

    def _on_error(self, err, text=""):
        self.error_text = text or self.player.errorString()
