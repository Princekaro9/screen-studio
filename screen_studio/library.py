"""Bibliothèque locale indexée dans SQLite et commandes de fichiers."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from screen_studio.config import app_data_dir
from screen_studio.editor import EditorDialog

LOG = logging.getLogger(__name__)
DB_PATH = app_data_dir() / "library.sqlite3"


def initialize_database() -> None:
    with sqlite3.connect(DB_PATH) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS videos (
            path TEXT PRIMARY KEY, name TEXT NOT NULL, modified REAL NOT NULL,
            size INTEGER NOT NULL, duration REAL NOT NULL DEFAULT 0,
            width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0,
            has_audio INTEGER NOT NULL DEFAULT 0)""")


def _probe_video(path: Path, ffprobe: str | None) -> dict:
    metadata = {"path": str(path), "name": path.name, "modified": path.stat().st_mtime,
                "size": path.stat().st_size, "duration": 0.0, "width": 0, "height": 0,
                "has_audio": False}
    if not ffprobe:
        return metadata
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,width,height", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=12, check=True)
        data = json.loads(result.stdout)
        metadata["duration"] = float(data.get("format", {}).get("duration") or 0)
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video" and not metadata["width"]:
                metadata["width"] = int(stream.get("width") or 0)
                metadata["height"] = int(stream.get("height") or 0)
            elif stream.get("codec_type") == "audio":
                metadata["has_audio"] = True
    except (OSError, subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
        LOG.warning("Métadonnées vidéo indisponibles pour %s: %s", path, exc)
    return metadata


def index_folder(folder: Path) -> list[dict]:
    initialize_database()
    folder.mkdir(parents=True, exist_ok=True)
    ffprobe = shutil.which("ffprobe")
    videos = sorted(folder.glob("*.mp4"), key=lambda item: item.stat().st_mtime, reverse=True)
    indexed: list[dict] = []
    with sqlite3.connect(DB_PATH) as db:
        cached = {row[0]: row[1:] for row in db.execute("SELECT path,modified,size,duration,width,height,has_audio FROM videos")}
        current_paths: set[str] = set()
        for path in videos:
            key = str(path.resolve())
            current_paths.add(key)
            stat = path.stat()
            old = cached.get(key)
            if old and float(old[0]) == stat.st_mtime and int(old[1]) == stat.st_size:
                item = {"path": key, "name": path.name, "modified": stat.st_mtime, "size": stat.st_size,
                        "duration": float(old[2]), "width": int(old[3]), "height": int(old[4]), "has_audio": bool(old[5])}
            else:
                item = _probe_video(path, ffprobe)
                item["path"] = key
                db.execute("""INSERT INTO videos(path,name,modified,size,duration,width,height,has_audio)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name, modified=excluded.modified, size=excluded.size,
                    duration=excluded.duration, width=excluded.width, height=excluded.height,
                    has_audio=excluded.has_audio""",
                    (key, item["name"], item["modified"], item["size"], item["duration"],
                     item["width"], item["height"], int(item["has_audio"])))
            indexed.append(item)
        for stale in set(cached) - current_paths:
            db.execute("DELETE FROM videos WHERE path=?", (stale,))
        db.commit()
    return indexed


class ScanSignals(QObject):
    finished = Signal(list)
    failed = Signal(str)


class ScanTask(QRunnable):
    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        self.signals = ScanSignals()

    def run(self) -> None:
        try:
            self.signals.finished.emit(index_folder(self.folder))
        except Exception as exc:
            LOG.exception("Indexation de la bibliothèque impossible")
            self.signals.failed.emit(str(exc))


class LibraryPage(QWidget):
    def __init__(self, config: dict, language: str = "fr", parent=None) -> None:
        super().__init__(parent)
        initialize_database()
        self.config = config
        self.language = language
        self.folder = Path(config.get("recordings_dir", Path.home() / "Videos" / "Karo Screen Studio"))
        self.videos: list[dict] = []
        self.pool = QThreadPool(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(34, 30, 34, 28)
        layout.setSpacing(16)
        heading = QHBoxLayout()
        title = QLabel("Bibliothèque vidéo" if language == "fr" else "Video library")
        title.setObjectName("Title")
        heading.addWidget(title)
        heading.addStretch(1)
        self.refresh_button = QPushButton("Actualiser" if language == "fr" else "Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        heading.addWidget(self.refresh_button)
        layout.addLayout(heading)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher une vidéo…" if language == "fr" else "Search videos…")
        self.search.textChanged.connect(self._apply_filters)
        self.period = QComboBox()
        self.period.addItem("Toutes les dates" if language == "fr" else "Any date", 0)
        self.period.addItem("7 derniers jours" if language == "fr" else "Last 7 days", 7)
        self.period.addItem("30 derniers jours" if language == "fr" else "Last 30 days", 30)
        self.period.currentIndexChanged.connect(self._apply_filters)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.period)
        layout.addLayout(filters)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Nom", "Date", "Durée", "Résolution", "Taille"] if language == "fr" else ["Name", "Date", "Duration", "Resolution", "Size"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self.play_selected)
        layout.addWidget(self.table, 1)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        layout.addWidget(self.status)

        actions = QHBoxLayout()
        self.play_button = QPushButton("Lire" if language == "fr" else "Play")
        self.rename_button = QPushButton("Renommer" if language == "fr" else "Rename")
        self.delete_button = QPushButton("Supprimer" if language == "fr" else "Delete")
        self.folder_button = QPushButton("Ouvrir le dossier" if language == "fr" else "Open folder")
        self.edit_button = QPushButton("Éditer" if language == "fr" else "Edit")
        self.play_button.clicked.connect(self.play_selected)
        self.rename_button.clicked.connect(self.rename_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        self.folder_button.clicked.connect(self.open_folder)
        self.edit_button.clicked.connect(self.edit_selected)
        for button in (self.play_button, self.rename_button, self.delete_button, self.folder_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.edit_button)
        layout.addLayout(actions)
        self._set_actions_enabled(False)
        self.table.itemSelectionChanged.connect(lambda: self._set_actions_enabled(bool(self.table.selectionModel().selectedRows())))

    def showEvent(self, event) -> None:  # noqa: N802 - signature Qt
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        self.status.setText("Indexation des vidéos…" if self.language == "fr" else "Indexing videos…")
        self.refresh_button.setEnabled(False)
        task = ScanTask(self.folder)
        task.signals.finished.connect(self._loaded)
        task.signals.failed.connect(self._scan_failed)
        self.pool.start(task)

    def _loaded(self, videos: list[dict]) -> None:
        self.videos = videos
        self.refresh_button.setEnabled(True)
        self.status.setText(f"{len(videos)} vidéo(s) · {self.folder}")
        self._render_rows()

    def _scan_failed(self, message: str) -> None:
        self.refresh_button.setEnabled(True)
        self.status.setText(("Indexation impossible : " if self.language == "fr" else "Indexing failed: ") + message)

    def _render_rows(self) -> None:
        self.table.setRowCount(0)
        for video in self.videos:
            row = self.table.rowCount()
            self.table.insertRow(row)
            date = datetime.fromtimestamp(video["modified"]).strftime("%d/%m/%Y %H:%M")
            duration = video["duration"]
            resolution = f"{video['width']} × {video['height']}" if video["width"] else "—"
            size = f"{video['size'] / (1024 * 1024):.1f} Mo" if self.language == "fr" else f"{video['size'] / (1024 * 1024):.1f} MB"
            values = (video["name"], date, self._duration(duration), resolution, size)
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, video["path"])
                self.table.setItem(row, column, cell)
        self._apply_filters()

    @staticmethod
    def _duration(seconds: float) -> str:
        seconds = max(0, int(seconds or 0))
        return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"

    def _apply_filters(self) -> None:
        query = self.search.text().casefold()
        days = int(self.period.currentData() or 0)
        cutoff = datetime.now().timestamp() - days * 86400 if days else 0
        for row, video in enumerate(self.videos):
            visible = query in video["name"].casefold() and video["modified"] >= cutoff
            self.table.setRowHidden(row, not visible)

    def _selected(self) -> dict | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        path = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        return next((video for video in self.videos if video["path"] == path), None)

    def _set_actions_enabled(self, enabled: bool) -> None:
        for button in (self.play_button, self.rename_button, self.delete_button, self.edit_button):
            button.setEnabled(enabled)

    def play_selected(self) -> None:
        video = self._selected()
        if not video:
            return
        try:
            os.startfile(video["path"])
        except OSError as exc:
            QMessageBox.warning(self, "Lecture vidéo", str(exc))

    def rename_selected(self) -> None:
        video = self._selected()
        if not video:
            return
        name, accepted = QInputDialog.getText(self, "Renommer la vidéo", "Nouveau nom", text=Path(video["path"]).stem)
        if not accepted or not name.strip():
            return
        clean = name.strip().replace("/", "_").replace("\\", "_")
        if not clean.lower().endswith(".mp4"):
            clean += ".mp4"
        target = Path(video["path"]).with_name(clean)
        try:
            Path(video["path"]).rename(target)
        except OSError as exc:
            QMessageBox.critical(self, "Renommer la vidéo", str(exc))
            return
        self.refresh()

    def delete_selected(self) -> None:
        video = self._selected()
        if not video:
            return
        answer = QMessageBox.question(self, "Supprimer la vidéo", f"Supprimer définitivement « {video['name']} » ?",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            Path(video["path"]).unlink()
        except OSError as exc:
            QMessageBox.critical(self, "Supprimer la vidéo", str(exc))
            return
        self.refresh()

    def open_folder(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    def edit_selected(self) -> None:
        video = self._selected()
        if video:
            EditorDialog(Path(video["path"]), video, self).exec()
