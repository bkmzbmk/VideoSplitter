"""Главное окно VideoSplitter."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTime, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QRadioButton, QScrollArea, QSpinBox,
                               QSplitter, QTimeEdit, QVBoxLayout, QWidget)

from . import ffmpeg_tools as ft
from .jobs import FFmpegRunner, JobConfig, Pipeline
from .player import PlayerWidget

VIDEO_FILTER = ("Видео (*.mp4 *.mkv *.mov *.avi *.m4v *.ts *.mts *.m2ts *.webm *.wmv *.flv *.mpg *.mpeg);;"
                "Все файлы (*.*)")
TEST_SECONDS = 60


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("VideoSplitter — сжатие и разбиение видео")
        self.resize(1280, 780)
        self.setAcceptDrops(True)

        self.settings = QSettings("VideoSplitter", "VideoSplitter")
        self.info: ft.MediaInfo | None = None
        self.pipeline: Pipeline | None = None
        self.test_runner: FFmpegRunner | None = None
        self.test_bitrate: int | None = None
        self.test_file = str(Path(tempfile.gettempdir()) / "videosplitter_test.mp4")

        self._locate_ffmpeg()
        self._build_ui()
        self._load_settings()
        self._on_encoder_changed(restore=True)
        self._on_rate_changed()
        self._update_mode_widgets()
        self.update_plan()

        if not self.ffmpeg or not self.ffprobe:
            QMessageBox.warning(self, "Не найден ffmpeg", self._ffmpeg_help())

    # ================================================================== ffmpeg
    def _locate_ffmpeg(self):
        custom = self.settings.value("ffmpeg_dir", "", str) or None
        self.ffmpeg = ft.find_tool("ffmpeg", custom)
        self.ffprobe = ft.find_tool("ffprobe", custom)
        self.encoders = ft.available_encoders(self.ffmpeg) if self.ffmpeg else set()

    @staticmethod
    def _ffmpeg_help() -> str:
        return ("Для работы нужны ffmpeg и ffprobe (бесплатно).\n\n"
                "Способ 1: в PowerShell выполните\n    winget install Gyan.FFmpeg\n"
                "и перезапустите программу.\n\n"
                "Способ 2: скачайте сборку с gyan.dev или github.com/BtbN/FFmpeg-Builds и "
                "положите ffmpeg.exe и ffprobe.exe в папку ffmpeg\\bin рядом с программой "
                "(или укажите папку кнопкой «Папка ffmpeg…»).")

    def choose_ffmpeg_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка, где лежат ffmpeg.exe и ffprobe.exe")
        if not d:
            return
        self.settings.setValue("ffmpeg_dir", d)
        self._locate_ffmpeg()
        self._fill_encoders()
        self._on_encoder_changed()
        self._update_ffmpeg_label()
        if not self.ffmpeg or not self.ffprobe:
            QMessageBox.warning(self, "Не найден ffmpeg", "В этой папке нет ffmpeg/ffprobe.\n\n" + self._ffmpeg_help())

    def _update_ffmpeg_label(self):
        if self.ffmpeg and self.ffprobe:
            self.lbl_ffmpeg.setText(f"ffmpeg: {self.ffmpeg}")
            self.lbl_ffmpeg.setStyleSheet("color:gray;")
        else:
            self.lbl_ffmpeg.setText("ffmpeg не найден!")
            self.lbl_ffmpeg.setStyleSheet("color:#c0392b; font-weight:bold;")

    # ================================================================== UI
    def _build_ui(self):
        # ---- левая часть: плеер + журнал
        self.player = PlayerWidget()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(3000)
        f = QFont("Consolas")
        f.setStyleHint(QFont.Monospace)
        f.setPointSize(9)
        self.log.setFont(f)
        self.log.setPlaceholderText("Здесь будет журнал работы ffmpeg")

        left = QSplitter(Qt.Vertical)
        left.addWidget(self.player)
        left.addWidget(self.log)
        left.setStretchFactor(0, 4)
        left.setStretchFactor(1, 1)

        # ---- правая часть: настройки
        panel = QWidget()
        pl = QVBoxLayout(panel)

        # Файл
        g_file = QGroupBox("1. Видеофайл")
        lf = QVBoxLayout(g_file)
        b_open = QPushButton("Открыть видео…")
        b_open.clicked.connect(self.choose_file)
        self.lbl_info = QLabel("Откройте файл или перетащите его в окно.")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lf.addWidget(b_open)
        lf.addWidget(self.lbl_info)
        pl.addWidget(g_file)

        # Сжатие
        self.g_comp = QGroupBox("2. Сжать (перекодировать)")
        self.g_comp.setCheckable(True)
        self.g_comp.setChecked(False)
        self.g_comp.toggled.connect(self._on_compress_toggled)
        fc = QFormLayout(self.g_comp)
        self.cb_enc = QComboBox()
        self.cb_enc.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.cb_enc.setMinimumContentsLength(22)
        self._fill_encoders()
        self.cb_enc.currentIndexChanged.connect(lambda _: self._on_encoder_changed())
        fc.addRow("Кодек:", self.cb_enc)

        self.cb_rate = QComboBox()
        self.cb_rate.addItem("Размер: % от исходного (гарантированно меньше)", "percent")
        self.cb_rate.addItem("Постоянное качество (CRF / CQ)", "quality")
        self.cb_rate.setToolTip(
            "«% от исходного» — программа сама считает битрейт, итоговый файл будет\n"
            "примерно заданного размера.\n"
            "«Постоянное качество» — размер заранее неизвестен и может оказаться\n"
            "даже больше исходника, если исходник уже сильно сжат.")
        self.cb_rate.currentIndexChanged.connect(self._on_rate_changed)
        fc.addRow("Режим:", self.cb_rate)

        self.sp_pct = QSpinBox()
        self.sp_pct.setRange(10, 95)
        self.sp_pct.setSuffix(" %")
        self.sp_pct.setValue(60)
        self.sp_pct.valueChanged.connect(self._invalidate_test)
        self.lbl_pct = QLabel()
        self.lbl_pct.setStyleSheet("color:gray;")
        pct_box = QHBoxLayout()
        pct_box.addWidget(self.sp_pct)
        pct_box.addWidget(self.lbl_pct, 1)
        self.lbl_pct_cap = QLabel("Размер:")
        fc.addRow(self.lbl_pct_cap, pct_box)

        self.sp_q = QSpinBox()
        self.sp_q.valueChanged.connect(self._invalidate_test)
        self.lbl_qhint = QLabel()
        self.lbl_qhint.setWordWrap(True)
        self.lbl_qhint.setStyleSheet("color:gray;")
        self.lbl_q_cap = QLabel("Качество:")
        fc.addRow(self.lbl_q_cap, self.sp_q)
        fc.addRow("", self.lbl_qhint)

        self.chk_deint = QCheckBox("Убрать чересстрочность (деинтерлейс)")
        self.chk_deint.setToolTip("Нужно для ТВ-записей 1080i/576i: без этого сжатие хуже, "
                                  "а на движении видна «гребёнка».\n"
                                  "Включается автоматически, если файл чересстрочный.")
        self.chk_deint.toggled.connect(self._invalidate_test)
        fc.addRow(self.chk_deint)

        self.cb_preset = QComboBox()
        self.cb_preset.setToolTip("Медленнее = лучше сжатие при том же качестве")
        self.cb_preset.currentIndexChanged.connect(self._invalidate_test)
        fc.addRow("Скорость:", self.cb_preset)

        self.cb_scale = QComboBox()
        for h, t in ft.SCALES:
            self.cb_scale.addItem(t, h)
        self.cb_scale.currentIndexChanged.connect(self._invalidate_test)
        fc.addRow("Разрешение:", self.cb_scale)

        self.cb_audio = QComboBox()
        for k, t, _ in ft.AUDIO_MODES:
            self.cb_audio.addItem(t, k)
        self.cb_audio.currentIndexChanged.connect(self._invalidate_test)
        fc.addRow("Звук:", self.cb_audio)

        self.btn_test = QPushButton(f"Тест: сжать {TEST_SECONDS} с с текущей позиции")
        self.btn_test.setToolTip("Быстро оценить качество и итоговый размер")
        self.btn_test.clicked.connect(self.run_test)
        self.lbl_test = QLabel()
        self.lbl_test.setWordWrap(True)
        self.btn_open_test = QPushButton("Открыть тестовый фрагмент")
        self.btn_open_test.setEnabled(False)
        self.btn_open_test.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.test_file)))
        fc.addRow(self.btn_test)
        fc.addRow(self.lbl_test)
        fc.addRow(self.btn_open_test)

        self.chk_keep = QCheckBox("Сохранить также сжатый файл целиком")
        fc.addRow(self.chk_keep)
        pl.addWidget(self.g_comp)

        # Разбиение
        g_split = QGroupBox("3. Разбить на части (без потери качества)")
        gs = QGridLayout(g_split)
        self.rb_size = QRadioButton("По размеру, не больше:")
        self.rb_time = QRadioButton("По времени, части по:")
        self.rb_equal = QRadioButton("На равные части, штук:")
        self.rb_none = QRadioButton("Не разбивать")
        self.mode_group = QButtonGroup(self)
        for i, rb in enumerate((self.rb_size, self.rb_time, self.rb_equal, self.rb_none)):
            self.mode_group.addButton(rb, i)
        self.mode_group.idToggled.connect(lambda *_: (self._update_mode_widgets(), self.update_plan()))

        self.sp_size = QDoubleSpinBox()
        self.sp_size.setRange(0.05, 1000)
        self.sp_size.setDecimals(2)
        self.sp_size.setSingleStep(0.1)
        self.sp_size.setSuffix(" ГБ")
        self.sp_size.setValue(2.0)
        self.sp_margin = QSpinBox()
        self.sp_margin.setRange(0, 50)
        self.sp_margin.setSuffix(" %")
        self.sp_margin.setValue(10)
        self.sp_margin.setToolTip("Битрейт по ходу видео меняется — запас защищает от превышения.\n"
                                  "Если часть всё же выйдет больше лимита, программа переразобьёт короче.")
        size_box = QHBoxLayout()
        size_box.addWidget(self.sp_size)
        size_box.addWidget(QLabel("запас"))
        size_box.addWidget(self.sp_margin)

        self.te_len = QTimeEdit()
        self.te_len.setDisplayFormat("HH:mm:ss")
        self.te_len.setTime(QTime(0, 25, 0))
        self.sp_parts = QSpinBox()
        self.sp_parts.setRange(2, 999)
        self.sp_parts.setValue(8)

        gs.addWidget(self.rb_size, 0, 0)
        gs.addLayout(size_box, 0, 1)
        gs.addWidget(self.rb_time, 1, 0)
        gs.addWidget(self.te_len, 1, 1)
        gs.addWidget(self.rb_equal, 2, 0)
        gs.addWidget(self.sp_parts, 2, 1)
        gs.addWidget(self.rb_none, 3, 0)
        for w in (self.sp_size, self.sp_margin, self.sp_parts):
            w.valueChanged.connect(self.update_plan)
        self.te_len.timeChanged.connect(self.update_plan)

        self.lbl_plan = QLabel()
        self.lbl_plan.setWordWrap(True)
        self.lbl_plan.setStyleSheet("background:palette(alternate-base); padding:6px; border-radius:4px;")
        gs.addWidget(self.lbl_plan, 4, 0, 1, 2)
        pl.addWidget(g_split)

        # Куда сохранять
        g_out = QGroupBox("4. Куда сохранить")
        lo = QHBoxLayout(g_out)
        self.ed_out = QLineEdit()
        self.ed_out.setPlaceholderText("Папка исходного файла")
        b_out = QPushButton("…")
        b_out.setFixedWidth(32)
        b_out.clicked.connect(self.choose_out_dir)
        lo.addWidget(self.ed_out)
        lo.addWidget(b_out)
        pl.addWidget(g_out)
        pl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(panel)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(440)

        # Запуск
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.lbl_status = QLabel("Готов к работе")
        self.btn_start = QPushButton("▶  Начать")
        self.btn_start.setMinimumHeight(36)
        f2 = self.btn_start.font()
        f2.setBold(True)
        self.btn_start.setFont(f2)
        self.btn_start.clicked.connect(self.start_job)
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_job)
        self.btn_folder = QPushButton("Открыть папку")
        self.btn_folder.clicked.connect(self.open_out_folder)

        self.lbl_ffmpeg = QLabel()
        self.lbl_ffmpeg.setWordWrap(True)
        b_ff = QPushButton("Папка ffmpeg…")
        b_ff.clicked.connect(self.choose_ffmpeg_dir)
        self._update_ffmpeg_label()

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(scroll, 1)
        rl.addWidget(self.progress)
        rl.addWidget(self.lbl_status)
        bl = QHBoxLayout()
        bl.addWidget(self.btn_start, 2)
        bl.addWidget(self.btn_cancel, 1)
        bl.addWidget(self.btn_folder, 1)
        rl.addLayout(bl)
        fl = QHBoxLayout()
        fl.addWidget(self.lbl_ffmpeg, 1)
        fl.addWidget(b_ff)
        rl.addLayout(fl)

        main = QSplitter(Qt.Horizontal)
        main.addWidget(left)
        main.addWidget(right)
        main.setStretchFactor(0, 3)
        main.setStretchFactor(1, 1)
        main.setSizes([780, 500])
        self.setCentralWidget(main)

        QShortcut(QKeySequence(Qt.Key_Space), self, activated=self.player.toggle)
        QShortcut(QKeySequence(Qt.Key_Left), self, activated=lambda: self.player.skip(-5))
        QShortcut(QKeySequence(Qt.Key_Right), self, activated=lambda: self.player.skip(5))

        self.settings_widgets = [g_file, self.g_comp, g_split, g_out, self.btn_start, b_ff]

    def _fill_encoders(self):
        cur = self.cb_enc.currentData() if self.cb_enc.count() else None
        self.cb_enc.blockSignals(True)
        self.cb_enc.clear()
        model = self.cb_enc.model()
        for e in ft.ENCODERS:
            ok = e.ffname in self.encoders
            self.cb_enc.addItem(e.title + ("" if ok else "  (нет в вашем ffmpeg)"), e.key)
            if not ok:
                model.item(self.cb_enc.count() - 1).setEnabled(False)
        if cur:
            i = self.cb_enc.findData(cur)
            if i >= 0:
                self.cb_enc.setCurrentIndex(i)
        self.cb_enc.blockSignals(False)

    # ================================================================== settings
    def _load_settings(self):
        s = self.settings
        i = self.cb_enc.findData(s.value("enc", "x265", str))
        if i >= 0:
            self.cb_enc.setCurrentIndex(i)
        self._saved_q = s.value("quality", 0, int)
        self._saved_preset = s.value("preset", "", str)
        self.cb_scale.setCurrentIndex(max(0, self.cb_scale.findData(s.value("scale", 0, int))))
        self.cb_audio.setCurrentIndex(max(0, self.cb_audio.findData(s.value("audio", "aac160", str))))
        self.g_comp.setChecked(s.value("compress", False, bool))
        self.cb_rate.setCurrentIndex(max(0, self.cb_rate.findData(s.value("rate_mode", "percent", str))))
        self.sp_pct.setValue(s.value("percent", 60, int))
        self.chk_keep.setChecked(s.value("keep", False, bool))
        mode = s.value("mode", 0, int)
        (self.mode_group.button(mode) or self.rb_size).setChecked(True)
        self.sp_size.setValue(s.value("size_gb", 2.0, float))
        self.sp_margin.setValue(s.value("margin", 10, int))
        self.te_len.setTime(QTime(0, 0).addSecs(s.value("seg_sec", 1500, int)))
        self.sp_parts.setValue(s.value("parts", 8, int))
        geo = s.value("geometry")
        if geo:
            self.restoreGeometry(geo)

    def _save_settings(self):
        s = self.settings
        s.setValue("enc", self.cb_enc.currentData())
        s.setValue("quality", self.sp_q.value())
        s.setValue("rate_mode", self._rate_mode())
        s.setValue("percent", self.sp_pct.value())
        s.setValue("preset", self.cb_preset.currentText())
        s.setValue("scale", self.cb_scale.currentData())
        s.setValue("audio", self.cb_audio.currentData())
        s.setValue("compress", self.g_comp.isChecked())
        s.setValue("keep", self.chk_keep.isChecked())
        s.setValue("mode", self.mode_group.checkedId())
        s.setValue("size_gb", self.sp_size.value())
        s.setValue("margin", self.sp_margin.value())
        s.setValue("seg_sec", QTime(0, 0).secsTo(self.te_len.time()))
        s.setValue("parts", self.sp_parts.value())
        s.setValue("geometry", self.saveGeometry())

    # ================================================================== reactions
    def _encoder(self) -> ft.Encoder:
        return ft.ENCODERS_BY_KEY[self.cb_enc.currentData() or "x265"]

    def _on_encoder_changed(self, restore: bool = False):
        e = self._encoder()
        self.sp_q.blockSignals(True)
        self.sp_q.setRange(e.q_min, e.q_max)
        q = getattr(self, "_saved_q", 0) if restore else 0
        self.sp_q.setValue(q if e.q_min <= q <= e.q_max else e.q_default)
        self.sp_q.blockSignals(False)
        self.lbl_qhint.setText("Меньше число — лучше качество и больше файл.\n" + e.hint)
        self.cb_preset.blockSignals(True)
        self.cb_preset.clear()
        self.cb_preset.addItems(e.presets)
        p = getattr(self, "_saved_preset", "") if restore else ""
        self.cb_preset.setCurrentText(p if p in e.presets else e.preset_default)
        self.cb_preset.blockSignals(False)
        self._invalidate_test()

    def _on_compress_toggled(self, on: bool):
        self.update_plan()

    def _rate_mode(self) -> str:
        return self.cb_rate.currentData() or "percent"

    def _on_rate_changed(self, *_):
        pct = self._rate_mode() == "percent"
        for w in (self.sp_pct, self.lbl_pct, self.lbl_pct_cap):
            w.setVisible(pct)
        for w in (self.sp_q, self.lbl_qhint, self.lbl_q_cap):
            w.setVisible(not pct)
        self._invalidate_test()

    def _target_kbps(self) -> int:
        if not self.info or self._rate_mode() != "percent":
            return 0
        return ft.target_video_kbps(self.info, self.sp_pct.value(), self.cb_audio.currentData())

    def _estimated_bitrate(self) -> int | None:
        """Ожидаемый общий битрейт результата (бит/с) или None, если неизвестен."""
        if not self.info:
            return None
        if not self.g_comp.isChecked():
            return self.info.bitrate
        if self.test_bitrate:
            return self.test_bitrate
        if self._rate_mode() == "percent":
            return int(self.info.size * self.sp_pct.value() / 100 * 8 / self.info.duration)
        return None

    def _invalidate_test(self, *_):
        if self.test_bitrate is not None:
            self.lbl_test.setText("Настройки изменились — повторите тест для новой оценки.")
        self.test_bitrate = None
        if hasattr(self, "lbl_pct"):
            k = self._target_kbps()
            self.lbl_pct.setText(f"видео ≈ {k} кбит/с" if k else "")
        self.update_plan()

    def _update_mode_widgets(self):
        m = self.mode_group.checkedId()
        self.sp_size.setEnabled(m == 0)
        self.sp_margin.setEnabled(m == 0)
        self.te_len.setEnabled(m == 1)
        self.sp_parts.setEnabled(m == 2)

    def _mode_key(self) -> str:
        return {0: "size", 1: "time", 2: "equal", 3: "none"}.get(self.mode_group.checkedId(), "size")

    # ================================================================== plan
    def update_plan(self, *_):
        if not hasattr(self, "lbl_plan"):
            return
        info = self.info
        if not info:
            self.lbl_plan.setText("Откройте видео, чтобы увидеть план разбиения.")
            self.player.set_markers([], 0)
            return
        dur = info.duration
        compress = self.g_comp.isChecked()
        bitrate = self._estimated_bitrate()
        mode = self._mode_key()
        lines = []
        warn = False
        if compress:
            if bitrate:
                est = bitrate * dur / 8
                lines.append(f"После сжатия ≈ {ft.fmt_size(est)} "
                             f"(сейчас {ft.fmt_size(info.size)}, {est / info.size * 100:.0f} %).")
                if est >= info.size * 0.97:
                    warn = True
                    lines.append("⚠ Сжатие НЕ уменьшит файл! Исходник уже сильно сжат. "
                                 "Выберите режим «Размер: % от исходного» или увеличьте число "
                                 "качества / уменьшите разрешение.")
            else:
                lines.append("Итоговый размер станет известен после сжатия. "
                             "Сделайте тест — появится оценка.")

        cuts: list[float] | None
        if mode == "time":
            cuts = ft.cuts_by_length(dur, QTime(0, 0).secsTo(self.te_len.time()))
        elif mode == "equal":
            cuts = ft.cuts_equal(dur, self.sp_parts.value())
        elif mode == "size":
            limit = self.sp_size.value() * 1024 ** 3
            if not bitrate:
                cuts = None
                lines.append("Длина частей будет рассчитана автоматически после сжатия, "
                             f"чтобы каждая была не больше {self.sp_size.value():g} ГБ.")
            elif bitrate * dur / 8 <= limit * (1 - self.sp_margin.value() / 100):
                cuts = []
            else:
                cuts = ft.cuts_equal(dur, ft.parts_for_size(dur, bitrate, limit, self.sp_margin.value()))
        else:
            cuts = []

        if cuts is not None:
            n = len(cuts) + 1
            if n == 1:
                lines.append("Результат: 1 файл, без разбиения."
                             if mode != "none" or compress else "Ничего делать не нужно.")
            else:
                bounds = [0.0, *cuts, dur]
                lens = [b - a for a, b in zip(bounds, bounds[1:])]
                txt = f"Будет {ft.plural(n, 'часть', 'части', 'частей')}, по ≈ {ft.fmt_time(max(lens))}"
                if bitrate:
                    txt += f", ≈ {ft.fmt_size(bitrate * max(lens) / 8)} каждая"
                lines.append(txt + ".")
                lines.append("Красные отметки на шкале плеера — места разрезов. "
                             "Разрез идёт по ближайшему ключевому кадру, "
                             "длина частей может отличаться на несколько секунд.")
            self.player.set_markers(cuts, dur)
        else:
            self.player.set_markers([], dur)
        self.lbl_plan.setText("\n".join(lines))
        self.lbl_plan.setStyleSheet(
            "padding:6px; border-radius:4px; "
            + ("background:#fdecea; color:#a93226;" if warn else "background:palette(alternate-base);"))

    # ================================================================== file
    def choose_file(self):
        start = self.settings.value("last_dir", "", str)
        path, _ = QFileDialog.getOpenFileName(self, "Открыть видео", start, VIDEO_FILTER)
        if path:
            self.open_file(path)

    def open_file(self, path: str):
        if self._busy():
            return
        if not self.ffprobe:
            QMessageBox.warning(self, "Не найден ffmpeg", self._ffmpeg_help())
            return
        try:
            info = ft.probe(self.ffprobe, path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка", f"Не удалось прочитать файл:\n{e}")
            return
        if info.duration <= 0:
            QMessageBox.critical(self, "Ошибка", "Не удалось определить длительность видео.")
            return
        self.info = info
        self.settings.setValue("last_dir", str(Path(path).parent))
        self.ed_out.setText(str(Path(path).parent))
        self.test_bitrate = None
        self.lbl_test.clear()
        self.btn_open_test.setEnabled(False)

        res = f"{info.width}×{info.height}" if info.width else "—"
        self.lbl_info.setText(
            f"<b>{Path(path).name}</b><br>"
            f"Длительность: {ft.fmt_time(info.duration)} &nbsp; Размер: {ft.fmt_size(info.size)}<br>"
            f"Видео: {info.vcodec or '—'}, {res}, {info.fps:.2f} к/с, "
            f"{info.vbitrate / 1e6:.1f} Мбит/с"
            f"{' — <b>чересстрочное</b>' if info.interlaced else ''}<br>"
            f"Звук: {info.acodec or 'нет'}"
            f"{f' ({info.audio_streams} дорожки)' if info.audio_streams > 1 else ''}"
            f" &nbsp; Общий битрейт: {info.bitrate / 1e6:.1f} Мбит/с")
        self.chk_deint.setChecked(info.interlaced)
        self.player.load(path)
        self.log.appendPlainText(f"Открыт файл: {path}")
        self.update_plan()

    def choose_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для результата", self.ed_out.text())
        if d:
            self.ed_out.setText(d)

    def _out_dir(self) -> str:
        d = self.ed_out.text().strip()
        if not d and self.info:
            d = str(Path(self.info.path).parent)
        return d

    def open_out_folder(self):
        d = self._out_dir()
        if d and os.path.isdir(d):
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    # drag & drop
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        for url in ev.mimeData().urls():
            if url.isLocalFile():
                self.open_file(url.toLocalFile())
                break

    # ================================================================== test
    def run_test(self):
        if not self.info or self._busy():
            return
        dur = self.info.duration
        length = min(TEST_SECONDS, dur)
        start = min(self.player.position_sec(), max(0.0, dur - length))
        self.player.pause()
        try:
            if os.path.exists(self.test_file):
                os.remove(self.test_file)
        except OSError:
            self.test_file = str(Path(tempfile.gettempdir()) / f"videosplitter_test_{os.getpid()}.mp4")
        e = self._encoder()
        cmd = ft.compress_cmd(self.ffmpeg, self.info.path, self.test_file, e, self.sp_q.value(),
                              self.cb_preset.currentText(), self.cb_scale.currentData(),
                              self.info.height, self.cb_audio.currentData(), start=start, length=length,
                              kbps=self._target_kbps(), deinterlace=self.chk_deint.isChecked())
        self.test_runner = FFmpegRunner(self)
        self.test_runner.log.connect(self.log.appendPlainText)
        self.test_runner.progress.connect(
            lambda t, sp: (self.progress.setValue(int(100 * t / length)),
                           self.lbl_status.setText(f"Тест: {t:.0f} из {length:.0f} с"
                                                   + (f" · {sp:.2f}x" if sp else ""))))
        self.test_runner.done.connect(lambda ok, err: self._test_done(ok, err, length, start))
        self.log.appendPlainText(f"== Тест сжатия с {ft.fmt_time(start)}, {length:.0f} с")
        self._set_busy(True)
        self.test_runner.start(cmd)

    def _test_done(self, ok: bool, err: str, length: float, start: float):
        self._set_busy(False)
        self.progress.setValue(100 if ok else 0)
        if not ok:
            self.lbl_status.setText("Тест не удался")
            self.lbl_test.setText("Ошибка: " + err)
            if self._encoder().key in ("nvenc", "amf", "qsv"):
                self.lbl_test.setText(self.lbl_test.text() +
                                      "\nВозможно, этой видеокарты нет — выберите другой кодек.")
            return
        size = os.path.getsize(self.test_file)
        self.test_bitrate = int(size * 8 / length)
        total = self.test_bitrate * self.info.duration / 8
        ratio = self.info.size / total if total else 0
        self.lbl_test.setText(
            f"Фрагмент {length:.0f} с (с {ft.fmt_time(start)}): {ft.fmt_size(size)}.\n"
            f"Весь файл ≈ {ft.fmt_size(total)} вместо {ft.fmt_size(self.info.size)} "
            + (f"(в {ratio:.1f} раза меньше). " if ratio >= 1.03 else
               "— ⚠ БОЛЬШЕ или столько же, сколько исходник! ")
            + "Оценка примерная: сложные сцены весят больше.")
        self.lbl_status.setText("Тест готов — откройте фрагмент и оцените качество")
        self.btn_open_test.setEnabled(True)
        self.update_plan()

    # ================================================================== job
    def _busy(self) -> bool:
        return bool((self.pipeline and self.pipeline.runner.running())
                    or (self.test_runner and self.test_runner.running()))

    def _set_busy(self, busy: bool):
        for w in self.settings_widgets:
            w.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)

    def start_job(self):
        if self._busy():
            return
        if not self.ffmpeg or not self.ffprobe:
            QMessageBox.warning(self, "Не найден ffmpeg", self._ffmpeg_help())
            return
        if not self.info:
            QMessageBox.information(self, "Нет файла", "Сначала откройте видео.")
            return
        compress = self.g_comp.isChecked()
        mode = self._mode_key()
        if not compress and mode == "none":
            QMessageBox.information(self, "Нечего делать",
                                    "Включите сжатие или выберите способ разбиения.")
            return
        out_dir = self._out_dir()
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, "Ошибка", f"Не удалось создать папку:\n{e}")
            return

        stem = Path(self.info.path).stem
        cfg = JobConfig(
            ffmpeg=self.ffmpeg, ffprobe=self.ffprobe, src=self.info, out_dir=out_dir, stem=stem,
            compress=compress, enc_key=self._encoder().key, quality=self.sp_q.value(),
            preset=self.cb_preset.currentText(), scale_h=self.cb_scale.currentData(),
            audio_key=self.cb_audio.currentData(), keep_compressed=self.chk_keep.isChecked(),
            rate_mode=self._rate_mode(), percent=self.sp_pct.value(),
            deinterlace=self.chk_deint.isChecked(),
            mode=mode, seg_len=QTime(0, 0).secsTo(self.te_len.time()),
            size_limit=self.sp_size.value() * 1024 ** 3, margin_pct=self.sp_margin.value(),
            parts=self.sp_parts.value())

        if mode == "time" and cfg.seg_len < 5:
            QMessageBox.warning(self, "Слишком коротко", "Укажите длину части хотя бы 5 секунд.")
            return
        if compress and os.path.normcase(os.path.abspath(cfg.compressed_path)) == \
                os.path.normcase(os.path.abspath(self.info.path)):
            QMessageBox.warning(self, "Ошибка", "Имя результата совпадает с исходным файлом.")
            return

        # Предупредить о перезаписи
        existing = [p.name for p in Path(out_dir).glob(f"{stem}_part[0-9][0-9]*")]
        if compress and os.path.exists(cfg.compressed_path):
            existing.append(Path(cfg.compressed_path).name)
        if existing:
            r = QMessageBox.question(
                self, "Файлы уже есть",
                "В папке уже есть файлы с такими именами:\n  " + "\n  ".join(existing[:8])
                + ("\n  …" if len(existing) > 8 else "") + "\n\nПерезаписать?")
            if r != QMessageBox.Yes:
                return

        free = self._free_space(out_dir)
        need = (self.test_bitrate * self.info.duration / 8 * 2 if compress and self.test_bitrate
                else self.info.size * (2 if compress else 1))
        if free is not None and free < need:
            r = QMessageBox.question(
                self, "Мало места",
                f"Свободно {ft.fmt_size(free)}, а может понадобиться около {ft.fmt_size(need)}.\n"
                "Всё равно продолжить?")
            if r != QMessageBox.Yes:
                return

        self._save_settings()
        self.player.pause()
        self.log.appendPlainText("")
        self.pipeline = Pipeline(cfg, self)
        self.pipeline.log.connect(self.log.appendPlainText)
        self.pipeline.progress.connect(self._on_progress)
        self.pipeline.finished.connect(self._job_finished)
        self._set_busy(True)
        self.progress.setValue(0)
        self.pipeline.start()

    @staticmethod
    def _free_space(path: str):
        try:
            import shutil
            return shutil.disk_usage(path).free
        except OSError:
            return None

    def _on_progress(self, pct: int, text: str):
        self.progress.setValue(pct)
        self.lbl_status.setText(text)

    def _job_finished(self, ok: bool, summary: str):
        self._set_busy(False)
        self.log.appendPlainText(summary)
        self.lbl_status.setText(summary.splitlines()[0])
        if not ok:
            self.progress.setValue(0)
            if not summary.startswith("Отменено"):
                QMessageBox.critical(self, "Ошибка", summary)
            return
        box = QMessageBox(self)
        box.setWindowTitle("Готово")
        box.setIcon(QMessageBox.Information)
        box.setText(summary)
        b_open = box.addButton("Открыть папку", QMessageBox.ActionRole)
        box.addButton(QMessageBox.Ok)
        box.exec()
        if box.clickedButton() is b_open:
            self.open_out_folder()

    def cancel_job(self):
        if self.pipeline and self.pipeline.runner.running():
            if QMessageBox.question(self, "Отмена", "Остановить обработку?") == QMessageBox.Yes:
                self.pipeline.cancel()
        elif self.test_runner and self.test_runner.running():
            self.test_runner.kill()

    def closeEvent(self, ev):
        if self._busy():
            if QMessageBox.question(self, "Идёт обработка",
                                    "Обработка ещё идёт. Прервать и выйти?") != QMessageBox.Yes:
                ev.ignore()
                return
            if self.pipeline:
                self.pipeline.cancel()
            if self.test_runner:
                self.test_runner.kill()
        self._save_settings()
        self.player.unload()
        try:
            if os.path.exists(self.test_file):
                os.remove(self.test_file)
        except OSError:
            pass
        ev.accept()
