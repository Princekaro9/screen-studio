"""Interface PySide6 de SCREEN STUDIO."""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout,
    QWidget,
)
from PySide6.QtSvg import QSvgRenderer

from screen_studio import __version__
from screen_studio.capture import CapturePage
from screen_studio.config import LOG_PATH, default_recordings_dir, load_config, save_config
from screen_studio.locales import tr
from screen_studio.library import LibraryPage

STYLESHEET = """
QWidget { background: #F6F5F9; color: #282536; font-family: 'Inter', 'Segoe UI'; font-size: 13px; }
QLabel { background: transparent; }
QFrame#Sidebar { background: #30265D; border-right: 1px solid #483B78; }
QFrame#Card { background: #FFFFFF; border: 1px solid #E4E1EC; border-radius: 7px; }
QLabel#Muted { color: #6D687C; }
QLabel#Eyebrow { color: #625B77; font-size: 11px; font-weight: 650; }
QLabel#Title { font-size: 25px; font-weight: 650; }
QLabel#Metric { font-size: 27px; font-weight: 650; }
QPushButton { background: #F1EFF6; border: 1px solid #DCD8E8; border-radius: 5px; padding: 9px 13px; text-align: left; }
QPushButton:hover { background: #E9E5F3; border-color: #A89CCF; }
QPushButton:disabled { color: #9C98A7; background: #F4F3F7; }
QPushButton#Primary { background: #7058C8; border: 0; color: #FFFFFF; font-weight: 700; padding: 11px 16px; }
QPushButton#Primary:hover { background: #806BD4; }
QPushButton#Nav { background: transparent; border: 0; color: #EEEAF9; padding: 11px 12px; }
QPushButton#Nav:hover, QPushButton#Nav[selected="true"] { background: #493C77; color: #FFFFFF; }
QComboBox, QSpinBox { background: #FFFFFF; border: 1px solid #DCD8E8; border-radius: 5px; padding: 8px; min-width: 86px; }
QComboBox QAbstractItemView { background: #FFFFFF; selection-background-color: #E5DFFA; color: #282536; }
QCheckBox { spacing: 7px; background: transparent; }
QCheckBox::indicator { width: 15px; height: 15px; accent-color: #8D7CFF; }
QSlider::groove:horizontal { height: 4px; background: #E3DFED; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #806BD4; border-radius: 2px; }
QSlider::handle:horizontal { background: #FFFFFF; border: 2px solid #7058C8; width: 12px; margin: -5px 0; border-radius: 7px; }
QProgressBar { background: #EEEAF6; border: 0; border-radius: 3px; }
QProgressBar::chunk { background: #806BD4; border-radius: 3px; }
QTabWidget { background: transparent; }
QTabWidget::pane { background: #FFFFFF; border: 1px solid #E4E1EC; border-radius: 7px; top: -1px; }
QTabBar::tab { background: #ECEAF2; color: #5F5A6E; border: 1px solid #E0DCE9; padding: 8px 15px; margin-right: 4px; }
QTabBar::tab:selected { background: #FFFFFF; color: #352B5C; border-bottom: 2px solid #7058C8; }
QScrollArea { border: 0; background: transparent; }
QScrollBar:vertical { width: 8px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: #C9C4D7; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def setup_logging() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=LOG_PATH, level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        encoding="utf-8",
    )


def label(text: str, object_name: str | None = None) -> QLabel:
    item = QLabel(text)
    if object_name:
        item.setObjectName(object_name)
    return item


def card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("Card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(10)
    return frame, layout


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.config = load_config()
        self.language = str(self.config.get("language", "fr"))
        self.setWindowTitle(tr(self.language, "app_name"))
        self.logo_path = Path(__file__).parent / "assets" / "screen_studio_mark.svg"
        renderer = QSvgRenderer(str(self.logo_path))
        icon_pixmap = QPixmap(128, 128)
        icon_pixmap.fill(Qt.GlobalColor.transparent)
        from PySide6.QtGui import QPainter
        painter = QPainter(icon_pixmap)
        renderer.render(painter)
        painter.end()
        self.setWindowIcon(QIcon(icon_pixmap))
        self.resize(1180, 760)
        self.setMinimumSize(900, 620)
        self.nav_buttons: dict[str, QPushButton] = {}

        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.setCentralWidget(root)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(225)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 22, 18, 18)
        side.setSpacing(8)
        brand_row = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon_pixmap.scaled(38, 38, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        wordmark = QLabel("SCREEN STUDIO")
        wordmark.setStyleSheet("font-size: 14px; font-weight: 750; letter-spacing: .4px; color: #FFFFFF;")
        brand_row.addWidget(logo)
        brand_row.addWidget(wordmark)
        brand_row.addStretch(1)
        side.addLayout(brand_row)
        side.addSpacing(26)
        self.stack = QStackedWidget()
        self.pages = [self.dashboard_page(), CapturePage(self.config, self.language), LibraryPage(self.config, self.language), self.settings_page()]
        for page in self.pages:
            self.stack.addWidget(page)
        for index, key in enumerate(("dashboard", "studio", "library", "settings")):
            button = QPushButton(tr(self.language, key))
            button.setObjectName("Nav")
            button.clicked.connect(lambda checked=False, i=index: self.navigate(i))
            side.addWidget(button)
            self.nav_buttons[key] = button
        side.addStretch(1)
        root_layout.addWidget(sidebar)
        root_layout.addWidget(self.stack, 1)
        self.navigate(0)

    def navigate(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, button in enumerate(self.nav_buttons.values()):
            button.setProperty("selected", "true" if i == index else "false")
            button.style().unpolish(button)
            button.style().polish(button)

    def closeEvent(self, event) -> None:  # noqa: N802 - signature Qt
        capture_page = self.pages[1]
        capture_page.shutdown()
        logging.info("Arrêt de SCREEN STUDIO")
        event.accept()

    def page_shell(self, title: str, subtitle: str | None = None) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(34, 30, 34, 28)
        layout.setSpacing(20)
        layout.addWidget(label(title, "Title"))
        if subtitle:
            layout.addWidget(label(subtitle, "Muted"))
        return page, layout

    def dashboard_page(self) -> QWidget:
        page, layout = self.page_shell(tr(self.language, "welcome"), tr(self.language, "welcome_sub"))
        top = QHBoxLayout()
        top.addStretch(1)
        new_button = QPushButton("＋  " + tr(self.language, "new_capture"))
        new_button.setObjectName("Primary")
        new_button.clicked.connect(lambda: self.navigate(1))
        top.addWidget(new_button)
        layout.insertLayout(2, top)

        recordings_dir = Path(self.config.get("recordings_dir", default_recordings_dir()))
        videos = list(recordings_dir.glob("*.mp4")) if recordings_dir.exists() else []
        drive_root = recordings_dir.anchor or Path.home().anchor
        usage = shutil.disk_usage(drive_root or Path.home())
        stats = QHBoxLayout()
        for title, value in (("recordings", str(len(videos))), ("total_time", "—"), ("disk_space", f"{usage.free / (1024 ** 3):.0f} Go")):
            box, box_layout = card()
            box_layout.addWidget(label(tr(self.language, title), "Eyebrow"))
            box_layout.addWidget(label(value, "Metric"))
            stats.addWidget(box, 1)
        layout.addLayout(stats)

        body = QHBoxLayout()
        recent, recent_layout = card()
        recent_layout.addWidget(label(tr(self.language, "recent"), "Title"))
        if videos:
            for video in sorted(videos, key=lambda item: item.stat().st_mtime, reverse=True)[:5]:
                recent_layout.addWidget(label(video.name, "Muted"))
        else:
            recent_layout.addWidget(label(tr(self.language, "empty_recent"), "Muted"))
        recent_layout.addStretch(1)
        devices, device_layout = card()
        device_layout.addWidget(label(tr(self.language, "devices"), "Title"))
        for name, detail in (("▣  " + tr(self.language, "screen"), tr(self.language, "ready_later")),
                             ("▧  " + tr(self.language, "phone"), tr(self.language, "connect_later"))):
            device_layout.addWidget(label(name))
            device_layout.addWidget(label(detail, "Muted"))
            device_layout.addSpacing(8)
        device_layout.addStretch(1)
        body.addWidget(recent, 3)
        body.addWidget(devices, 2)
        layout.addLayout(body, 1)
        return page

    def information_page(self, section: str) -> QWidget:
        title_key, desc_key = ("studio_title", "studio_desc") if section == "studio" else ("library_title", "library_desc")
        page, layout = self.page_shell(tr(self.language, title_key))
        panel, panel_layout = card()
        panel_layout.addWidget(label(tr(self.language, desc_key), "Muted"))
        notice = label(tr(self.language, "not_available"), "Eyebrow")
        panel_layout.addWidget(notice)
        layout.addWidget(panel)
        layout.addStretch(1)
        return page

    def settings_page(self) -> QWidget:
        page, layout = self.page_shell(tr(self.language, "settings_title"))
        general, general_layout = card()
        general_layout.addWidget(label(tr(self.language, "general"), "Title"))
        language_row = QHBoxLayout()
        language_row.addWidget(label(tr(self.language, "language")))
        self.language_combo = QComboBox()
        self.language_combo.addItem("Français", "fr")
        self.language_combo.addItem("English", "en")
        self.language_combo.setCurrentIndex(0 if self.language == "fr" else 1)
        language_row.addWidget(self.language_combo)
        language_row.addStretch(1)
        general_layout.addLayout(language_row)

        storage, storage_layout = card()
        storage_layout.addWidget(label(tr(self.language, "storage"), "Title"))
        folder_row = QHBoxLayout()
        self.folder_value = QLabel(str(self.config.get("recordings_dir", default_recordings_dir())))
        self.folder_value.setObjectName("Muted")
        self.folder_value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        folder_row.addWidget(self.folder_value, 1)
        choose = QPushButton(tr(self.language, "choose_folder"))
        choose.clicked.connect(self.choose_folder)
        folder_row.addWidget(choose)
        storage_layout.addLayout(folder_row)

        save_button = QPushButton(tr(self.language, "save"))
        save_button.setObjectName("Primary")
        save_button.clicked.connect(self.save_settings)
        layout.addWidget(general)
        layout.addWidget(storage)
        layout.addWidget(save_button, 0, Qt.AlignLeft)
        about, about_layout = card()
        about_layout.addWidget(label(tr(self.language, "about"), "Title"))
        about_layout.addWidget(label(f"{tr(self.language, 'app_name')} · {tr(self.language, 'version')} {__version__}", "Muted"))
        layout.addWidget(about)
        layout.addStretch(1)
        return page

    def choose_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, tr(self.language, "browse_title"), self.folder_value.text())
        if selected:
            self.folder_value.setText(selected)

    def save_settings(self) -> None:
        old_language = self.language
        self.config["language"] = self.language_combo.currentData()
        self.config["recordings_dir"] = self.folder_value.text()
        try:
            save_config(self.config)
        except OSError:
            logging.exception("Impossible d'enregistrer les préférences")
            QMessageBox.critical(self, tr(self.language, "settings_title"), "Impossible d’enregistrer les préférences.")
            return
        QMessageBox.information(self, tr(self.language, "settings_title"), tr(self.language, "saved"))
        if old_language != self.config["language"]:
            QMessageBox.information(self, tr(old_language, "settings_title"), tr(old_language, "language_changed"))


def main() -> int:
    setup_logging()
    logging.info("Démarrage de SCREEN STUDIO")
    app = QApplication(sys.argv)
    app.setApplicationName("SCREEN STUDIO")
    app.setFont(QFont("Inter", 10))
    app.setStyleSheet(STYLESHEET)
    window = MainWindow()
    window.show()
    return app.exec()
