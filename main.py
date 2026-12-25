"""VideoSplitter — сжатие и разбиение больших видеофайлов на части.

Запуск:  python main.py  [путь_к_видео]
"""
import sys

from PySide6.QtWidgets import QApplication

from videosplitter.main_window import MainWindow


def _excepthook(exc_type, exc, tb):
    """Без консоли (pythonw) ошибки не видны — пишем в error.log и показываем окно."""
    import traceback
    from pathlib import Path
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        (Path(__file__).resolve().parent / "error.log").write_text(text, encoding="utf-8")
    except OSError:
        pass
    try:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, "VideoSplitter — ошибка", text[-3000:])
    except Exception:  # noqa: BLE001
        pass


def main():
    sys.excepthook = _excepthook
    app = QApplication(sys.argv)
    app.setApplicationName("VideoSplitter")
    app.setOrganizationName("VideoSplitter")
    app.setStyle("Fusion")
    win = MainWindow()
    win.show()
    if len(sys.argv) > 1:
        win.open_file(sys.argv[1])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
