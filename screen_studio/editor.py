"""Éditeur simple : rognage des bords ou suppression d'une portion."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QMessageBox, QPushButton, QVBoxLayout,
)


class EditorDialog(QDialog):
    def __init__(self, source: Path, metadata: dict, parent=None) -> None:
        super().__init__(parent)
        self.source = source
        self.metadata = metadata
        self.ffmpeg = shutil.which("ffmpeg")
        self.setWindowTitle(f"Éditeur · {source.name}")
        self.resize(600, 440)
        layout = QVBoxLayout(self)
        title = QLabel(source.name)
        title.setObjectName("Title")
        layout.addWidget(title)
        self.preview_button = QPushButton("Lire dans le lecteur vidéo")
        self.preview_button.clicked.connect(self._play_preview)
        layout.addWidget(self.preview_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.timeline = QLabel(f"00:00  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  {self._format(metadata.get('duration', 0))}")
        self.timeline.setStyleSheet("color:#A092FF; font-family:Consolas; padding:12px 4px;")
        layout.addWidget(self.timeline)
        form = QFormLayout()
        self.trim_start = self._time_input(0)
        self.trim_end = self._time_input(float(metadata.get("duration") or 0))
        form.addRow("Début conservé (secondes)", self.trim_start)
        form.addRow("Fin conservée (secondes)", self.trim_end)
        layout.addLayout(form)
        self.cut_enabled = QCheckBox("Supprimer aussi une portion au milieu")
        self.cut_enabled.toggled.connect(self._toggle_cut)
        layout.addWidget(self.cut_enabled)
        cut_form = QFormLayout()
        self.cut_start = self._time_input(0)
        self.cut_end = self._time_input(0)
        self.cut_start.setEnabled(False)
        self.cut_end.setEnabled(False)
        cut_form.addRow("Début de la portion supprimée", self.cut_start)
        cut_form.addRow("Fin de la portion supprimée", self.cut_end)
        layout.addLayout(cut_form)
        layout.addStretch(1)
        self.status = QLabel("Les coupes sont réencodées pour respecter précisément les limites choisies.")
        self.status.setObjectName("Muted")
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.export_button = QPushButton("Exporter la vidéo")
        self.export_button.setObjectName("Primary")
        self.export_button.clicked.connect(self._export)
        close = QPushButton("Fermer")
        close.clicked.connect(self.close)
        actions.addStretch(1)
        actions.addWidget(close)
        actions.addWidget(self.export_button)
        layout.addLayout(actions)
        self.process: QProcess | None = None

    @staticmethod
    def _format(seconds: float) -> str:
        seconds = max(0, int(seconds or 0))
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    def _time_input(self, value: float) -> QDoubleSpinBox:
        field = QDoubleSpinBox()
        field.setRange(0, max(0.1, float(self.metadata.get("duration") or 0)))
        field.setDecimals(2)
        field.setSingleStep(1.0)
        field.setValue(min(value, field.maximum()))
        field.setSuffix(" s")
        return field

    def _toggle_cut(self, enabled: bool) -> None:
        self.cut_start.setEnabled(enabled)
        self.cut_end.setEnabled(enabled)

    def _play_preview(self) -> None:
        try:
            os.startfile(str(self.source))
        except OSError as exc:
            QMessageBox.warning(self, "Lecture vidéo", str(exc))

    def _export(self) -> None:
        duration = float(self.metadata.get("duration") or 0)
        start, end = self.trim_start.value(), self.trim_end.value()
        if end <= start or end > duration + 0.05:
            QMessageBox.warning(self, "Découpage", "La fin doit être postérieure au début et rester dans la durée de la vidéo.")
            return
        remove_start, remove_end = self.cut_start.value(), self.cut_end.value()
        if self.cut_enabled.isChecked() and not (start < remove_start < remove_end < end):
            QMessageBox.warning(self, "Suppression de portion", "La portion à supprimer doit être comprise entre le début et la fin conservés.")
            return
        if not self.ffmpeg:
            QMessageBox.critical(self, "Export vidéo", "FFmpeg est introuvable.")
            return
        target, _ = QFileDialog.getSaveFileName(self, "Exporter la vidéo", str(self.source.with_name(self.source.stem + "-export.mp4")), "Vidéo MP4 (*.mp4)")
        if not target:
            return
        output = Path(target)
        if output.suffix.lower() != ".mp4":
            output = output.with_suffix(".mp4")
        args = ["-hide_banner", "-y"]
        if not self.cut_enabled.isChecked():
            args.extend(["-ss", f"{start:.3f}", "-i", str(self.source), "-t", f"{end-start:.3f}",
                         "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "ultrafast",
                         "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output)])
        else:
            has_audio = bool(self.metadata.get("has_audio"))
            filters = [f"[0:v]trim=start={start:.3f}:end={remove_start:.3f},setpts=PTS-STARTPTS[v0]",
                       f"[0:v]trim=start={remove_end:.3f}:end={end:.3f},setpts=PTS-STARTPTS[v1]"]
            if has_audio:
                filters.extend([f"[0:a]atrim=start={start:.3f}:end={remove_start:.3f},asetpts=PTS-STARTPTS[a0]",
                                f"[0:a]atrim=start={remove_end:.3f}:end={end:.3f},asetpts=PTS-STARTPTS[a1]",
                                "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vout][aout]"])
            else:
                filters.append("[v0][v1]concat=n=2:v=1:a=0[vout]")
            args.extend(["-i", str(self.source), "-filter_complex", ";".join(filters), "-map", "[vout]"])
            if has_audio:
                args.extend(["-map", "[aout]"])
            args.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p"])
            if has_audio:
                args.extend(["-c:a", "aac", "-b:a", "192k"])
            args.extend(["-movflags", "+faststart", str(output)])
        self.process = QProcess(self)
        self.process.setProgram(self.ffmpeg)
        self.process.setArguments(args)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.finished.connect(lambda code, status: self._export_finished(output, code, status))
        self.process.start()
        self.export_button.setEnabled(False)
        self.status.setText("Exportation en cours…")

    def _export_finished(self, output: Path, code: int, status: QProcess.ExitStatus) -> None:
        self.export_button.setEnabled(True)
        if status == QProcess.NormalExit and code == 0 and output.exists():
            self.status.setText(f"Export terminé : {output}")
            QMessageBox.information(self, "Export vidéo", "La vidéo a été exportée.")
        else:
            detail = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")[-1200:] if self.process else ""
            self.status.setText("L’export a échoué.")
            QMessageBox.critical(self, "Export vidéo", "FFmpeg n’a pas pu terminer l’export.\n\n" + detail)
