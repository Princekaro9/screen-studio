"""Capture écran locale par FFmpeg gdigrab sous Windows."""

from __future__ import annotations

import logging
import ctypes
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
import re

from PySide6.QtCore import QObject, QProcess, QTimer, Qt, Signal, QSize, QThreadPool, QRect, QRunnable
from PySide6.QtGui import QImage, QPixmap, QPainter, QPen, QColor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout, QWidget, QSlider, QSpinBox, QProgressBar,
    QInputDialog, QDialog, QScrollArea, QTabWidget,
)

from screen_studio.config import default_recordings_dir, save_config
from screen_studio.audio import AudioCaptureManager
from screen_studio.audio import DeviceScanTask
from screen_studio.locales import tr
from screen_studio.mobile import FrameBridge, MobileServer, PairingDialog

LOG = logging.getLogger(__name__)
RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}


def _physical_monitor_rects() -> list[tuple[int, int, int, int]]:
    """Lit les rectangles natifs en pixels physiques, utiles pour gdigrab."""
    try:
        from ctypes import wintypes

        class Rect(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        class MonitorInfoEx(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", Rect), ("rcWork", Rect),
                        ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

        found: list[tuple[int, int, int, int]] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                           ctypes.POINTER(Rect), wintypes.LPARAM)
        user32 = ctypes.windll.user32
        user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfoEx))
        user32.GetMonitorInfoW.restype = wintypes.BOOL

        def callback(handle, _dc, _rect, _data):
            info = MonitorInfoEx()
            info.cbSize = ctypes.sizeof(info)
            if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
                bounds = info.rcMonitor
                found.append((bounds.left, bounds.top, bounds.right-bounds.left, bounds.bottom-bounds.top))
            return True

        callback_ref = callback_type(callback)
        user32.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(Rect), callback_type, wintypes.LPARAM)
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        user32.EnumDisplayMonitors(None, None, callback_ref, 0)
        return found
    except Exception:
        return []


def _visible_window_titles() -> list[str]:
    """Retourne les titres visibles utilisables par la capture gdigrab."""
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        titles: list[str] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL

        def callback(hwnd, _data):
            if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length:
                    text = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, text, length + 1)
                    title = text.value.strip()
                    if title and "SCREEN STUDIO" not in title:
                        titles.append(title)
            return True

        callback_ref = callback_type(callback)
        user32.EnumWindows(callback_ref, 0)
        return sorted(set(titles), key=str.casefold)
    except Exception:
        LOG.exception("Énumération des fenêtres Windows impossible")
        return []


def _directshow_video_devices() -> list[str]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    try:
        result = subprocess.run([ffmpeg, "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        output = result.stdout + "\n" + result.stderr
        section = ""
        devices = []
        for line in output.splitlines():
            if "DirectShow video devices" in line:
                section = "video"
            elif "DirectShow audio devices" in line:
                section = "audio"
            elif section == "video" and "Alternative name" not in line:
                match = re.search(r'"(.+?)"\s+\([^)]*\)', line)
                if match and match.group(1) not in devices:
                    devices.append(match.group(1))
        return devices
    except (OSError, subprocess.SubprocessError):
        LOG.exception("Énumération des caméras USB DirectShow impossible")
        return []


class UsbDeviceSignals(QObject):
    finished = Signal(list)


class UsbDeviceScanTask(QRunnable):
    def __init__(self) -> None:
        super().__init__()
        self.signals = UsbDeviceSignals()

    def run(self) -> None:
        self.signals.finished.emit(_directshow_video_devices())


class RegionSelectOverlay(QDialog):
    """Sélectionne une zone par glisser-déposer sur l'écran choisi."""

    def __init__(self, screen, physical_rect: tuple[int, int, int, int], language: str = "fr", parent=None) -> None:
        super().__init__(parent)
        self.screen = screen
        self.physical_rect = physical_rect
        self.language = language
        self.origin = None
        self.selection = QRect()
        self.region: tuple[int, int, int, int] | None = None
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen.geometry())

    def paintEvent(self, _event) -> None:  # noqa: N802 - signature Qt
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(5, 8, 12, 170))
        painter.setPen(QPen(QColor("#F1F4F5"), 1))
        instruction = ("Glissez pour choisir la zone · Échap pour annuler" if self.language == "fr"
                       else "Drag to select an area · Esc to cancel")
        painter.drawText(QRect(24, 18, self.width()-48, 38), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, instruction)
        if not self.selection.isNull():
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(self.selection, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor("#8D7CFF"), 2))
            painter.drawRect(self.selection)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - signature Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.position().toPoint()
            self.selection = QRect(self.origin, self.origin)
            self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - signature Qt
        if self.origin is not None:
            self.selection = QRect(self.origin, event.position().toPoint()).normalized()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - signature Qt
        if event.button() != Qt.MouseButton.LeftButton or self.origin is None:
            return
        self.selection = QRect(self.origin, event.position().toPoint()).normalized()
        if self.selection.width() < 16 or self.selection.height() < 16:
            self.origin = None
            self.selection = QRect()
            self.update()
            return
        scale = self.screen.devicePixelRatio()
        x0, y0, _width, _height = self.physical_rect
        self.region = (x0 + round(self.selection.x()*scale), y0 + round(self.selection.y()*scale),
                       round(self.selection.width()*scale), round(self.selection.height()*scale))
        self.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - signature Qt
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)


class CaptureController(QObject):
    """Pilote un ou plusieurs segments FFmpeg pour pause/reprise sans perdre la vidéo."""

    state_changed = Signal(str)
    elapsed_changed = Signal(int)
    completed = Signal(str)
    failed = Signal(str)
    audio_warning = Signal(str)
    source_warning = Signal(str)

    def __init__(self, output_dir: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.output_dir = output_dir
        self.language = "fr"
        self.process: QProcess | None = None
        self.finalizer: QProcess | None = None
        self.camera_process: QProcess | None = None
        self.ffmpeg = shutil.which("ffmpeg")
        self.audio_manager = AudioCaptureManager(self)
        self.audio_manager.error.connect(self.audio_warning)
        self.audio_paths: dict[str, Path] = {}
        self.audio_options = {"microphone": None, "system": None, "phone": False, "gains": {}}
        self.state = "idle"
        self.region = (0, 0, 1280, 720)
        self.fps = 30
        self.resolution = (1920, 1080)
        self.capture_cursor = True
        self.window_title: str | None = None
        self.usb_camera_device: str | None = None
        self.session_dir: Path | None = None
        self.output_path: Path | None = None
        self.segments: list[Path] = []
        self.camera_segments: list[Path] = []
        self.segment_index = 0
        self.camera_segment_index = 0
        self.pending_action = ""
        self.pending_closures: set[str] = set()
        self.stderr_tail = ""
        self.started_at = 0.0
        self.elapsed_before_segment = 0.0
        self.camera_offset: float | None = None
        self.last_camera_image: QImage | None = None
        self.camera_active_segment: Path | None = None
        self.pip = {"shape": "Rectangle", "position": "Bas droite", "opacity": 100,
                    "border": 2, "mirror": False, "shadow": True}
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._tick)
        self.camera_timer = QTimer(self)
        self.camera_timer.setInterval(100)
        self.camera_timer.timeout.connect(self._write_camera_frame)

    def configure(self, region: tuple[int, int, int, int], fps: int, resolution: tuple[int, int], cursor: bool,
                  pip: dict | None = None, window_title: str | None = None) -> None:
        self.region = region
        self.fps = fps
        self.resolution = resolution
        self.capture_cursor = cursor
        self.window_title = window_title
        if pip:
            self.pip = {**self.pip, **pip}

    def configure_audio(self, microphone_id: str | None, system_id: str | None, phone_enabled: bool,
                        gains: dict[str, float]) -> None:
        self.audio_options = {"microphone": microphone_id, "system": system_id,
                              "phone": phone_enabled, "gains": gains}

    def configure_usb_camera(self, device_name: str | None) -> None:
        self.usb_camera_device = device_name

    def start(self) -> None:
        if not self.ffmpeg:
            self.failed.emit(tr(self.language, "ffmpeg_missing"))
            return
        if self.state not in ("idle", "completed", "failed"):
            return
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")[:23]
            self.output_path = self.output_dir / f"Capture_{stamp}.mp4"
            self.session_dir = self.output_dir / f".karo-session-{uuid.uuid4().hex[:10]}"
            self.session_dir.mkdir()
            self.audio_manager.configure(self.session_dir, self.audio_options["microphone"],
                self.audio_options["system"], self.audio_options["phone"], self.audio_options["gains"],
                elapsed_provider=lambda: self.elapsed_before_segment + max(0.0, time.monotonic() - self.started_at))
        except OSError as exc:
            self.failed.emit(f"{tr(self.language, 'prepare_error')} {exc}")
            return
        self.segments = []
        self.camera_segments = []
        self.segment_index = 0
        self.camera_segment_index = 0
        self.camera_offset = None
        self.elapsed_before_segment = 0
        self._start_segment()

    def pause(self) -> None:
        if self.state != "recording":
            return
        self.elapsed_before_segment += max(0.0, time.monotonic() - self.started_at)
        self.timer.stop()
        self._close_segments("pause")

    def resume(self) -> None:
        if self.state == "paused":
            self._start_segment()

    def stop(self) -> None:
        if self.state == "recording":
            self.elapsed_before_segment += max(0.0, time.monotonic() - self.started_at)
            self.timer.stop()
            self._close_segments("finalize")
        elif self.state == "paused":
            self._finalize()

    def _start_segment(self) -> None:
        if not self.ffmpeg or not self.session_dir:
            return
        self.state = "starting"
        self.state_changed.emit(self.state)
        x, y, width, height = self.region
        target_w, target_h = self.resolution
        segment = self.session_dir / f"segment-{self.segment_index:03d}.mp4"
        self.segment_index += 1
        if self.window_title:
            input_args = ["-f", "gdigrab", "-framerate", str(self.fps), "-draw_mouse",
                          "1" if self.capture_cursor else "0", "-i", f"title={self.window_title}"]
        else:
            input_args = ["-f", "gdigrab", "-framerate", str(self.fps), "-offset_x", str(x),
                          "-offset_y", str(y), "-video_size", f"{width}x{height}", "-draw_mouse",
                          "1" if self.capture_cursor else "0", "-i", "desktop"]
        args = ["-hide_banner", "-y", *input_args,
                "-an", "-vf", f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                "-r", str(self.fps), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
                "-movflags", "+faststart", str(segment)]
        process = QProcess(self)
        process.setProgram(self.ffmpeg)
        process.setArguments(args)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(lambda p=process: self._read_output(p))
        process.started.connect(self._segment_started)
        process.finished.connect(lambda code, status, p=process: self._segment_finished(p, code, status))
        process.errorOccurred.connect(lambda error, p=process: self._process_error(p, error))
        self.process = process
        self.segments.append(segment)
        process.start()

    def _segment_started(self) -> None:
        self.started_at = time.monotonic()
        self.state = "recording"
        self.state_changed.emit(self.state)
        self.audio_manager.start_segment()
        self.camera_timer.start()
        if self.usb_camera_device:
            self._start_camera_segment()
        elif self.last_camera_image is not None:
            self._start_camera_segment()

    def _read_output(self, process: QProcess) -> None:
        chunk = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace")
        if chunk:
            self.stderr_tail = (self.stderr_tail + chunk)[-2500:]

    def push_camera_frame(self, image: QImage) -> None:
        self.last_camera_image = image.copy()
        if self.state == "recording" and not self.camera_process:
            self._start_camera_segment()

    def _start_camera_segment(self) -> None:
        if not self.ffmpeg or not self.session_dir or self.camera_process or self.state != "recording":
            return
        segment = self.session_dir / f"camera-{self.camera_segment_index:03d}.mp4"
        self.camera_segment_index += 1
        if self.camera_offset is None:
            self.camera_offset = self.elapsed_before_segment + max(0.0, time.monotonic() - self.started_at)
        process = QProcess(self)
        process.setProgram(self.ffmpeg)
        if self.usb_camera_device:
            process.setArguments(["-hide_banner", "-y", "-f", "dshow",
                                  "-i", f"video={self.usb_camera_device}", "-an", "-vf",
                                  "scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
                                  "-r", "10", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
                                  "-movflags", "+faststart", str(segment)])
        else:
            process.setArguments(["-hide_banner", "-y", "-f", "rawvideo", "-pixel_format", "rgb24",
                                  "-video_size", "640x360", "-framerate", "10", "-i", "pipe:0",
                                  "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
                                  "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(segment)])
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(lambda p=process: self._read_output(p))
        process.finished.connect(lambda code, status, p=process: self._camera_segment_finished(p, code, status))
        process.errorOccurred.connect(lambda error, p=process: self._process_error(p, error))
        self.camera_process = process
        self.camera_active_segment = segment
        self.camera_segments.append(segment)
        process.start()

    def _write_camera_frame(self) -> None:
        if self.usb_camera_device or self.state != "recording" or self.last_camera_image is None:
            return
        if not self.camera_process:
            self._start_camera_segment()
        process = self.camera_process
        if not process or process.state() != QProcess.Running or process.bytesToWrite() > 2_000_000:
            return
        frame = self.last_camera_image.scaled(QSize(640, 360), Qt.AspectRatioMode.IgnoreAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_RGB888)
        process.write(frame.constBits().tobytes())

    def _close_segments(self, action: str) -> None:
        self.pending_action = action
        self.pending_closures = set()
        self.camera_timer.stop()
        self.audio_manager.pause()
        if self.process:
            self.pending_closures.add("screen")
            if self.process.state() == QProcess.Running:
                self.process.write(b"q\n")
        if self.camera_process:
            self.pending_closures.add("camera")
            if self.usb_camera_device and self.camera_process.state() == QProcess.Running:
                self.camera_process.write(b"q\n")
            elif not self.usb_camera_device:
                self.camera_process.closeWriteChannel()
        self._continue_after_segment_closure()

    def _segment_finished(self, process: QProcess | None, code: int, status: QProcess.ExitStatus) -> None:
        if process is None or process is not self.process:
            return
        process.deleteLater()
        self.process = None
        if status != QProcess.NormalExit or code != 0:
            detail = self.stderr_tail.strip()[-1000:]
            self._fail("FFmpeg a interrompu la capture." + (f"\n\n{detail}" if detail else ""))
            return
        self._segments_closed("screen")

    def _camera_segment_finished(self, process: QProcess, code: int, status: QProcess.ExitStatus) -> None:
        if process is not self.camera_process:
            return
        process.deleteLater()
        self.camera_process = None
        if status != QProcess.NormalExit or code != 0:
            segment = self.camera_active_segment
            self.camera_active_segment = None
            if segment:
                segment.unlink(missing_ok=True)
                if segment in self.camera_segments:
                    self.camera_segments.remove(segment)
            self.source_warning.emit("La caméra USB s’est déconnectée. L’enregistrement écran continue.")
            self.usb_camera_device = None
            if "camera" in self.pending_closures:
                self._segments_closed("camera")
            return
        self.camera_active_segment = None
        self._segments_closed("camera")

    def _segments_closed(self, kind: str) -> None:
        self.pending_closures.discard(kind)
        self._continue_after_segment_closure()

    def _continue_after_segment_closure(self) -> None:
        if self.pending_closures:
            return
        action, self.pending_action = self.pending_action, ""
        if action == "pause":
            self.state = "paused"
            self.state_changed.emit(self.state)
        elif action == "finalize":
            self._finalize()
        elif action:
            self._fail(tr(self.language, "unexpected_stop"))

    def _finalize(self) -> None:
        self.state = "finalizing"
        self.state_changed.emit(self.state)
        self.audio_paths = self.audio_manager.finalize()
        self.valid_screen_segments = [path for path in self.segments if path.exists() and path.stat().st_size > 0]
        self.valid_camera_segments = [path for path in self.camera_segments if path.exists() and path.stat().st_size > 0]
        if not self.valid_screen_segments or not self.output_path or not self.session_dir:
            self._fail(tr(self.language, "no_frames"))
            return
        if not self.valid_camera_segments:
            if not self.audio_paths:
                self._prepare_concat(self.valid_screen_segments, self.output_path, "screen-only")
                return
            self.screen_base = self.session_dir / "screen-base.mp4"
            self._prepare_concat(self.valid_screen_segments, self.screen_base, "screen")
            return
        self.screen_base = self.session_dir / "screen-base.mp4"
        self.camera_base = self.session_dir / "camera-base.mp4"
        self._prepare_concat(self.valid_screen_segments, self.screen_base, "screen")

    def _prepare_concat(self, files: list[Path], target: Path, stage: str) -> None:
        if len(files) == 1:
            try:
                files[0].replace(target)
            except OSError as exc:
                self._fail(f"{tr(self.language, 'finish_error')} {exc}")
                return
            self._concat_stage_finished(stage, True)
            return
        if not self.session_dir:
            self._fail(tr(self.language, "concat_error"))
            return
        listing = self.session_dir / f"{stage}-segments.txt"
        try:
            listing.write_text("".join(f"file '{p.name}'\n" for p in files), encoding="utf-8")
        except OSError as exc:
            self._fail(f"{tr(self.language, 'finish_error')} {exc}")
            return
        process = QProcess(self)
        process.setProgram(self.ffmpeg or "ffmpeg")
        process.setArguments(["-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(target)])
        process.setWorkingDirectory(str(self.session_dir))
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(lambda p=process: self._read_output(p))
        process.finished.connect(lambda code, status, p=process, s=stage: self._concat_finished(p, s, code, status))
        process.errorOccurred.connect(lambda error: self._process_error(process, error))
        self.finalizer = process
        process.start()

    def _concat_finished(self, process: QProcess, stage: str, code: int, status: QProcess.ExitStatus) -> None:
        process.deleteLater()
        self.finalizer = None
        self._concat_stage_finished(stage, status == QProcess.NormalExit and code == 0)

    def _concat_stage_finished(self, stage: str, success: bool) -> None:
        if not success:
            self._fail(tr(self.language, "concat_error") + " " + self.stderr_tail[-700:])
        elif stage == "screen-only":
            self._finish_success()
        elif stage == "screen":
            if self.valid_camera_segments:
                self._prepare_concat(self.valid_camera_segments, self.camera_base, "camera")
            elif self.audio_paths:
                self._compose_audio_only()
        elif stage == "camera":
            self._compose_camera()

    def _audio_filters(self, input_start: int) -> tuple[list[str], str]:
        parts = []
        labels = []
        for index, (key, path) in enumerate(self.audio_paths.items()):
            label = f"aud{index}"
            gain = max(0.0, min(2.0, float(self.audio_options.get("gains", {}).get(key, 1.0))))
            parts.append(f"[{input_start+index}:a]volume={gain:.2f}[{label}]")
            labels.append(f"[{label}]")
        target_duration = max(0.1, self.elapsed_before_segment)
        parts.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0,alimiter=limit=0.95,apad=whole_dur={target_duration:.3f},atrim=duration={target_duration:.3f}[aout]")
        return parts, "[aout]"

    def _compose_audio_only(self) -> None:
        if not self.screen_base or not self.output_path:
            self._fail(tr(self.language, "finish_error") + " fichiers temporaires manquants")
            return
        args = ["-hide_banner", "-y", "-i", str(self.screen_base)]
        for path in self.audio_paths.values():
            args.extend(["-i", str(path)])
        filters, _ = self._audio_filters(1)
        args.extend(["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[aout]",
                     "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(self.output_path)])
        self._run_composition(args)

    def _compose_camera(self) -> None:
        if not self.output_path or not self.screen_base or not self.camera_base:
            self._fail(tr(self.language, "finish_error") + " fichiers temporaires manquants")
            return
        video_w, video_h = self.resolution
        shape = self.pip.get("shape", "Rectangle")
        if shape == "Cercle":
            cam_w = cam_h = max(160, round(video_w * 0.19))
        else:
            cam_w = max(160, round(video_w * 0.25))
            cam_h = round(cam_w * 9 / 16)
        radius = 20
        opacity = max(10, min(100, int(self.pip.get("opacity", 100)))) / 100
        border = max(0, min(12, int(self.pip.get("border", 2))))
        chains = []
        if self.pip.get("mirror"):
            chains.append("hflip")
        if shape == "Cercle":
            chains.extend([f"scale={cam_w}:{cam_h}:force_original_aspect_ratio=increase", f"crop={cam_w}:{cam_h}", "format=rgba",
                           "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lte(pow(X-W/2,2)+pow(Y-H/2,2),pow(min(W,H)/2,2)),255,0)'"])
        else:
            chains.extend([f"scale={cam_w}:{cam_h}", "format=rgba"])
            if shape == "Coins arrondis":
                chains.append(f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='if(lte(pow(max(abs(X-W/2)-(W/2-{radius}),0),2)+pow(max(abs(Y-H/2)-(H/2-{radius}),0),2),{radius}*{radius}),255,0)'")
        chains.append(f"colorchannelmixer=aa={opacity:.2f}")
        if border:
            chains.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=0x8D7CFF@1:t={border}")
        filter_parts = [f"[1:v]setpts=PTS-STARTPTS+{self.camera_offset or 0.0:.3f}/TB,{','.join(chains)}[cam]"]
        if self.pip.get("shadow", True):
            filter_parts.append("[cam]split[camfront][camshadow]")
            filter_parts.append("[camshadow]colorchannelmixer=rr=0:gg=0:bb=0:aa=0.35,boxblur=8:1[shadow]")
            base_label = "base"
        else:
            filter_parts.append("[cam]null[camfront]")
            base_label = "0:v"
        position = self.pip.get("position", "Bas droite")
        pos = {"Haut gauche": (24, 24), "Haut droite": ("W-w-24", 24),
               "Bas gauche": (24, "H-h-24"), "Bas droite": ("W-w-24", "H-h-24")}.get(position, ("W-w-24", "H-h-24"))
        x, y = pos
        if self.pip.get("shadow", True):
            filter_parts.append(f"[0:v][shadow]overlay=x={x}+7:y={y}+7:eof_action=pass[base]")
        filter_parts.append(f"[{base_label}][camfront]overlay=x={x}:y={y}:eof_action=pass:shortest=0[vout]")
        graph = ";".join(filter_parts)
        args = ["-hide_banner", "-y", "-i", str(self.screen_base), "-i", str(self.camera_base)]
        for path in self.audio_paths.values():
            args.extend(["-i", str(path)])
        if self.audio_paths:
            audio_filters, _ = self._audio_filters(2)
            filter_parts.extend(audio_filters)
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]"])
        if self.audio_paths:
            args.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"])
        else:
            args.append("-an")
        args.extend(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
                     "-movflags", "+faststart", str(self.output_path)])
        self._run_composition(args)

    def _run_composition(self, args: list[str]) -> None:
        process = QProcess(self)
        process.setProgram(self.ffmpeg or "ffmpeg")
        process.setArguments(args)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(lambda p=process: self._read_output(p))
        process.finished.connect(lambda code, status, p=process: self._compose_finished(p, code, status))
        process.errorOccurred.connect(lambda error: self._process_error(process, error))
        self.finalizer = process
        process.start()

    def _compose_finished(self, process: QProcess, code: int, status: QProcess.ExitStatus) -> None:
        process.deleteLater()
        self.finalizer = None
        if status == QProcess.NormalExit and code == 0 and self.output_path and self.output_path.exists():
            self._finish_success()
        else:
            self._fail("La composition écran + caméra a échoué. " + self.stderr_tail[-900:])

    def _finish_success(self) -> None:
        self.state = "completed"
        self.state_changed.emit(self.state)
        if self.session_dir:
            shutil.rmtree(self.session_dir, ignore_errors=True)
        if self.output_path:
            self.completed.emit(str(self.output_path))

    def _fail(self, message: str) -> None:
        self.state = "failed"
        self.state_changed.emit(self.state)
        self.failed.emit(message)

    def _process_error(self, process: QProcess, error: QProcess.ProcessError) -> None:
        if error == QProcess.FailedToStart:
            self._fail(tr(self.language, "ffmpeg_start_error"))

    def _tick(self) -> None:
        elapsed = self.elapsed_before_segment + max(0.0, time.monotonic() - self.started_at)
        self.elapsed_changed.emit(int(elapsed))


class CapturePage(QWidget):
    """Commandes de capture écran de la phase 2."""

    def __init__(self, config: dict, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.config = config
        self.language = language
        self.frame_bridge = FrameBridge(self)
        self.mobile_server = MobileServer(self.frame_bridge, self)
        self.mobile_server.status_changed.connect(self._mobile_status)
        self.frame_bridge.frame_received.connect(self._camera_frame)
        self.frame_bridge.phone_connected.connect(self._phone_connected)
        self.pair_dialog: PairingDialog | None = None
        self.phone_is_connected = False
        self.controller = CaptureController(Path(config.get("recordings_dir", default_recordings_dir())), self)
        self.controller.language = language
        self.controller.state_changed.connect(self._update_state)
        self.controller.elapsed_changed.connect(self._update_clock)
        self.controller.completed.connect(self._completed)
        self.controller.failed.connect(self._failed)
        self.controller.audio_warning.connect(self._audio_warning)
        self.controller.source_warning.connect(self._audio_warning)
        self.frame_bridge.audio_received.connect(self.controller.audio_manager.feed_phone_audio)
        self.controller.audio_manager.level_changed.connect(self._audio_level)
        self.audio_pool = QThreadPool(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 22, 28, 20)
        outer.setSpacing(12)
        title = QLabel(tr(language, "studio_title"))
        title.setObjectName("Title")
        outer.addWidget(title)
        self.status = QLabel(tr(language, "capture_ready"))
        self.status.setObjectName("Muted")
        outer.addWidget(self.status)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 6, 0)
        content_layout.setSpacing(12)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        preview = QFrame()
        preview.setObjectName("Card")
        preview_layout = QVBoxLayout(preview)
        preview_layout.setContentsMargins(24, 20, 24, 20)
        preview_row = QHBoxLayout()
        screen_box, screen_layout = self._card()
        screen_layout.addStretch(1)
        screen_layout.addWidget(QLabel(tr(language, "capture_preview")), 0, Qt.AlignCenter)
        screen_layout.addWidget(QLabel(tr(language, "capture_independent")), 0, Qt.AlignCenter)
        screen_layout.addStretch(1)
        camera_box, camera_layout = self._card()
        camera_layout.addWidget(self._eyebrow(tr(language, "phone")))
        self.camera_preview = QLabel(tr(language, "phone_waiting"))
        self.camera_preview.setAlignment(Qt.AlignCenter)
        self.camera_preview.setMinimumSize(220, 150)
        self.camera_preview.setStyleSheet("background:#EEECF3; border-radius:5px; color:#625B77;")
        camera_layout.addWidget(self.camera_preview, 1)
        self.phone_status = QLabel(tr(language, "phone_offline"))
        self.phone_status.setObjectName("Muted")
        camera_layout.addWidget(self.phone_status)
        preview_row.addWidget(screen_box, 3)
        preview_row.addWidget(camera_box, 2)
        preview_layout.addLayout(preview_row)
        content_layout.addWidget(preview)

        phone_actions = QHBoxLayout()
        self.connect_phone_button = QPushButton(tr(language, "connect_phone"))
        self.connect_phone_button.clicked.connect(self._connect_phone)
        self.disconnect_phone_button = QPushButton(tr(language, "disconnect_phone"))
        self.disconnect_phone_button.clicked.connect(self.mobile_server.stop)
        self.disconnect_phone_button.setEnabled(False)
        phone_actions.addWidget(self.connect_phone_button)
        phone_actions.addWidget(self.disconnect_phone_button)
        phone_actions.addStretch(1)
        content_layout.addLayout(phone_actions)

        settings, settings_layout = self._card()
        settings_layout.addWidget(self._eyebrow("Écran et qualité" if language == "fr" else "Screen and quality"))
        controls = QHBoxLayout()
        self.screen_combo = QComboBox()
        self.screen_items: list[tuple[int, int, int, int]] = []
        self.screen_screens = QApplication.screens()
        physical_rects = _physical_monitor_rects()
        for screen_index, screen in enumerate(self.screen_screens):
            rect = screen.geometry()
            scale = screen.devicePixelRatio()
            bounds = physical_rects[screen_index] if screen_index < len(physical_rects) else (
                round(rect.x()*scale), round(rect.y()*scale), round(rect.width()*scale), round(rect.height()*scale))
            self.screen_combo.addItem(screen.name() or f"{tr(language, 'screen_name')} {screen_index+1}", bounds)
            self.screen_items.append(bounds)
        if len(self.screen_items) > 1:
            left = min(item[0] for item in self.screen_items)
            top = min(item[1] for item in self.screen_items)
            right = max(item[0]+item[2] for item in self.screen_items)
            bottom = max(item[1]+item[3] for item in self.screen_items)
            union = (left, top, right-left, bottom-top)
            self.screen_combo.addItem(tr(language, "all_screens"), union)
            self.screen_items.append(union)
        self.custom_region: tuple[int, int, int, int] | None = None
        self.selected_window: str | None = None
        self.screen_combo.currentIndexChanged.connect(self._screen_changed)
        controls.addWidget(self.screen_combo, 2)
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems(RESOLUTIONS.keys())
        self.resolution_combo.setCurrentText("1080p")
        controls.addWidget(self.resolution_combo)
        self.fps_combo = QComboBox()
        self.fps_combo.addItems(("24 FPS", "30 FPS", "60 FPS"))
        self.fps_combo.setCurrentText("30 FPS")
        controls.addWidget(self.fps_combo)
        self.cursor_check = QCheckBox(tr(language, "capture_cursor"))
        self.cursor_check.setChecked(True)
        controls.addWidget(self.cursor_check)
        settings_layout.addLayout(controls)
        source_row = QHBoxLayout()
        self.window_button = QPushButton(tr(language, "select_window"))
        self.window_button.clicked.connect(self._choose_window)
        self.region_button = QPushButton(tr(language, "select_region"))
        self.region_button.clicked.connect(self._choose_region)
        self.source_label = QLabel(tr(language, "whole_display"))
        self.source_label.setObjectName("Muted")
        source_row.addWidget(self.window_button)
        source_row.addWidget(self.region_button)
        source_row.addWidget(self.source_label, 1)
        settings_layout.addLayout(source_row)
        usb_row = QHBoxLayout()
        usb_row.addWidget(QLabel(tr(language, "usb_camera")))
        self.usb_camera_combo = QComboBox()
        self.usb_camera_combo.addItem(tr(language, "usb_none"), None)
        usb_row.addWidget(self.usb_camera_combo, 1)
        self.usb_refresh_button = QPushButton(tr(language, "usb_refresh"))
        self.usb_refresh_button.clicked.connect(self._scan_usb_cameras)
        usb_row.addWidget(self.usb_refresh_button)
        usb_note = QLabel(tr(language, "usb_note"))
        usb_note.setObjectName("Muted")
        usb_row.addWidget(usb_note, 2)
        settings_layout.addLayout(usb_row)
        self.usb_camera_combo.currentIndexChanged.connect(self._usb_selection_changed)
        self.usb_pool = QThreadPool(self)
        self.usb_tasks: set[UsbDeviceScanTask] = set()
        self._scan_usb_cameras()
        settings_layout.addWidget(self._eyebrow("Caméra dans la vidéo" if language == "fr" else "Camera overlay"))
        pip_controls = QHBoxLayout()
        self.shape_combo = QComboBox()
        self.shape_combo.addItems((tr(language, "shape_rectangle"), tr(language, "shape_rounded"), tr(language, "shape_circle")))
        self.position_combo = QComboBox()
        self.position_combo.addItems((tr(language, "position_tl"), tr(language, "position_tr"), tr(language, "position_bl"), tr(language, "position_br")))
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(10, 100)
        self.opacity_slider.setValue(100)
        self.opacity_slider.setToolTip(tr(language, "opacity"))
        self.border_spin = QSpinBox()
        self.border_spin.setRange(0, 12)
        self.border_spin.setValue(2)
        self.border_spin.setSuffix(" px")
        self.mirror_check = QCheckBox(tr(language, "mirror"))
        self.shadow_check = QCheckBox(tr(language, "shadow"))
        self.shadow_check.setChecked(True)
        saved_pip = config.get("pip", {})
        if saved_pip:
            shape_name = {"Cercle": tr(language, "shape_circle"), "Coins arrondis": tr(language, "shape_rounded")}.get(saved_pip.get("shape"), tr(language, "shape_rectangle"))
            self.shape_combo.setCurrentText(shape_name)
            self.position_combo.setCurrentText({"Haut gauche": tr(language, "position_tl"), "Haut droite": tr(language, "position_tr"), "Bas gauche": tr(language, "position_bl"), "Bas droite": tr(language, "position_br")}.get(saved_pip.get("position"), tr(language, "position_br")))
            self.opacity_slider.setValue(int(saved_pip.get("opacity", 100)))
            self.border_spin.setValue(int(saved_pip.get("border", 2)))
            self.mirror_check.setChecked(bool(saved_pip.get("mirror", False)))
            self.shadow_check.setChecked(bool(saved_pip.get("shadow", True)))
        pip_controls.addWidget(self.shape_combo)
        pip_controls.addWidget(self.position_combo)
        pip_controls.addWidget(QLabel(tr(language, "opacity")))
        pip_controls.addWidget(self.opacity_slider, 1)
        pip_controls.addWidget(self.border_spin)
        pip_controls.addWidget(self.mirror_check)
        pip_controls.addWidget(self.shadow_check)
        settings_layout.addLayout(pip_controls)
        self.settings_tabs = QTabWidget()
        self.settings_tabs.addTab(settings, "Écran et caméra" if language == "fr" else "Screen and camera")

        audio_box, audio_layout = self._card()
        audio_layout.addWidget(self._eyebrow("Audio" if language == "fr" else "Audio"))
        self.microphone_combo = QComboBox()
        self.system_combo = QComboBox()
        self.microphone_combo.addItem(tr(language, "audio_scanning"), None)
        self.system_combo.addItem(tr(language, "audio_scanning"), None)
        self.microphone_gain = QSlider(Qt.Orientation.Horizontal)
        self.system_gain = QSlider(Qt.Orientation.Horizontal)
        self.phone_gain = QSlider(Qt.Orientation.Horizontal)
        for slider in (self.microphone_gain, self.system_gain, self.phone_gain):
            slider.setRange(0, 200)
            slider.setValue(100)
        mic_row = QHBoxLayout()
        mic_row.addWidget(QLabel(tr(language, "pc_microphone")), 1)
        mic_row.addWidget(self.microphone_combo, 3)
        mic_row.addWidget(QLabel(tr(language, "volume")))
        mic_row.addWidget(self.microphone_gain, 2)
        self.microphone_level = QProgressBar()
        self.microphone_level.setRange(0, 100)
        self.microphone_level.setTextVisible(False)
        self.microphone_level.setMaximumWidth(80)
        mic_row.addWidget(self.microphone_level)
        audio_layout.addLayout(mic_row)
        system_row = QHBoxLayout()
        system_row.addWidget(QLabel(tr(language, "system_audio")), 1)
        system_row.addWidget(self.system_combo, 3)
        system_row.addWidget(QLabel(tr(language, "volume")))
        system_row.addWidget(self.system_gain, 2)
        self.system_level = QProgressBar()
        self.system_level.setRange(0, 100)
        self.system_level.setTextVisible(False)
        self.system_level.setMaximumWidth(80)
        system_row.addWidget(self.system_level)
        audio_layout.addLayout(system_row)
        phone_row = QHBoxLayout()
        self.phone_mic_check = QCheckBox(tr(language, "phone_microphone"))
        self.phone_mic_gain = self.phone_gain
        phone_row.addWidget(self.phone_mic_check, 1)
        phone_row.addWidget(QLabel(tr(language, "volume")))
        phone_row.addWidget(self.phone_gain, 2)
        self.audio_level = QProgressBar()
        self.audio_level.setRange(0, 100)
        self.audio_level.setValue(0)
        self.audio_level.setTextVisible(False)
        self.audio_level.setMaximumWidth(150)
        phone_row.addWidget(self.audio_level)
        audio_layout.addLayout(phone_row)
        self.audio_status = QLabel(tr(language, "audio_hint"))
        self.audio_status.setObjectName("Muted")
        audio_layout.addWidget(self.audio_status)
        self.settings_tabs.addTab(audio_box, "Audio")
        content_layout.addWidget(self.settings_tabs)
        content_layout.addStretch(1)
        self.audio_devices_task = DeviceScanTask()
        self.audio_devices_task.signals.finished.connect(self._audio_devices_ready)
        self.audio_pool.start(self.audio_devices_task)

        bar = QHBoxLayout()
        self.clock = QLabel("00:00:00")
        self.clock.setStyleSheet("font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums;")
        bar.addWidget(self.clock)
        bar.addStretch(1)
        self.start_button = QPushButton(tr(language, "start_recording"))
        self.start_button.setObjectName("Primary")
        self.start_button.clicked.connect(self._start)
        self.pause_button = QPushButton(tr(language, "pause"))
        self.pause_button.clicked.connect(self._pause_resume)
        self.stop_button = QPushButton(tr(language, "stop_recording"))
        self.stop_button.clicked.connect(self.controller.stop)
        bar.addWidget(self.start_button)
        bar.addWidget(self.pause_button)
        bar.addWidget(self.stop_button)
        outer.addLayout(bar)
        self._update_state("idle")

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        return frame, layout

    @staticmethod
    def _eyebrow(text: str) -> QLabel:
        item = QLabel(text)
        item.setObjectName("Eyebrow")
        return item

    def _start(self) -> None:
        index = self.screen_combo.currentIndex()
        if not self.screen_items:
            QMessageBox.warning(self, tr(self.language, "capture_title"), tr(self.language, "no_screen"))
            return
        fps = int(self.fps_combo.currentText().split()[0])
        self.controller.output_dir = Path(self.config.get("recordings_dir", default_recordings_dir()))
        shape = {"Cercle": "Cercle", "Circle": "Cercle", "Coins arrondis": "Coins arrondis", "Rounded rectangle": "Coins arrondis"}.get(self.shape_combo.currentText(), "Rectangle")
        position_map = {tr(self.language, "position_tl"): "Haut gauche", tr(self.language, "position_tr"): "Haut droite",
                        tr(self.language, "position_bl"): "Bas gauche", tr(self.language, "position_br"): "Bas droite"}
        selected_region = self.custom_region or self.screen_items[index]
        self.controller.configure(selected_region, fps, RESOLUTIONS[self.resolution_combo.currentText()], self.cursor_check.isChecked(), {
            "shape": shape, "position": position_map[self.position_combo.currentText()],
            "opacity": self.opacity_slider.value(), "border": self.border_spin.value(),
            "mirror": self.mirror_check.isChecked(), "shadow": self.shadow_check.isChecked(),
        }, window_title=self.selected_window)
        microphone_id = self.microphone_combo.currentData()
        system_id = self.system_combo.currentData()
        audio = {"microphone": microphone_id, "system": system_id, "phone": self.phone_mic_check.isChecked(),
                 "gains": {"microphone": self.microphone_gain.value()/100,
                           "system": self.system_gain.value()/100, "phone": self.phone_gain.value()/100}}
        self.controller.configure_audio(microphone_id, system_id, audio["phone"], audio["gains"])
        self.controller.configure_usb_camera(self.usb_camera_combo.currentData())
        self.config["audio"] = audio
        self.config["pip"] = self.controller.pip.copy()
        try:
            save_config(self.config)
        except OSError:
            logging.exception("Impossible d'enregistrer les préférences d'incrustation")
        self.clock.setText("00:00:00")
        self.controller.start()

    def _screen_changed(self, _index: int) -> None:
        self.custom_region = None
        self.selected_window = None
        if hasattr(self, "source_label"):
            self.source_label.setText(tr(self.language, "whole_display"))

    def _choose_window(self) -> None:
        titles = _visible_window_titles()
        if not titles:
            QMessageBox.information(self, tr(self.language, "select_window"), tr(self.language, "no_windows"))
            return
        title, accepted = QInputDialog.getItem(self, tr(self.language, "select_window"),
                                               tr(self.language, "window_prompt"), titles, 0, False)
        if accepted and title:
            self.selected_window = title
            self.custom_region = None
            self.source_label.setText(f"{tr(self.language, 'window_source')}: {title}")

    def _choose_region(self) -> None:
        if not self.screen_screens or len(self.screen_items) < len(self.screen_screens):
            return
        selected = self.screen_combo.currentIndex()
        index = (selected if selected < len(self.screen_screens) else
                 next((i for i, screen in enumerate(self.screen_screens) if screen == QApplication.primaryScreen()), 0))
        screen = self.screen_screens[index]
        overlay = RegionSelectOverlay(screen, self.screen_items[index], self.language, self)
        if overlay.exec() == QDialog.DialogCode.Accepted and overlay.region:
            self.custom_region = overlay.region
            self.selected_window = None
            self.source_label.setText(f"{tr(self.language, 'custom_region')}: {overlay.region[2]} × {overlay.region[3]}")

    def _scan_usb_cameras(self) -> None:
        self.usb_refresh_button.setEnabled(False)
        task = UsbDeviceScanTask()
        self.usb_tasks.add(task)
        task.signals.finished.connect(lambda devices, worker=task: self._usb_scan_finished(worker, devices))
        self.usb_pool.start(task)

    def _usb_scan_finished(self, task: UsbDeviceScanTask, devices: list[str]) -> None:
        self.usb_tasks.discard(task)
        self._usb_devices_ready(devices)

    def _usb_devices_ready(self, devices: list[str]) -> None:
        selected = self.usb_camera_combo.currentData()
        self.usb_camera_combo.blockSignals(True)
        self.usb_camera_combo.clear()
        self.usb_camera_combo.addItem(tr(self.language, "usb_none"), None)
        for device in devices:
            self.usb_camera_combo.addItem(device, device)
        if selected:
            index = self.usb_camera_combo.findData(selected)
            if index >= 0:
                self.usb_camera_combo.setCurrentIndex(index)
        self.usb_camera_combo.blockSignals(False)
        self.usb_refresh_button.setEnabled(True)
        self._usb_selection_changed()

    def _usb_selection_changed(self, *_args) -> None:
        device = self.usb_camera_combo.currentData()
        if device:
            self.phone_status.setText(tr(self.language, "usb_camera_active").format(name=device))
        elif not self.phone_is_connected:
            self.phone_status.setText(tr(self.language, "phone_offline"))

    def _pause_resume(self) -> None:
        if self.controller.state == "recording":
            self.controller.pause()
        elif self.controller.state == "paused":
            self.controller.resume()

    def _update_state(self, state: str) -> None:
        recording = state == "recording"
        paused = state == "paused"
        busy = recording or paused or state in ("starting", "finalizing")
        self.start_button.setEnabled(not busy)
        self.pause_button.setEnabled(recording or paused)
        self.pause_button.setText(tr(self.language, "resume") if paused else tr(self.language, "pause"))
        self.stop_button.setEnabled(recording or paused)
        names = {"idle": "capture_ready", "starting": "status_starting", "recording": "status_recording", "paused": "status_paused", "finalizing": "status_finalizing", "completed": "status_complete", "failed": "status_failed"}
        self.status.setText(tr(self.language, names[state]) if state in names else state)
        if recording:
            self.controller.started_at = time.monotonic()
            self.controller.timer.start()
        elif not paused:
            self.controller.timer.stop()

    def _update_clock(self, seconds: int) -> None:
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        self.clock.setText(f"{hours:02d}:{minutes:02d}:{seconds:02d}")

    def _completed(self, path: str) -> None:
        self.status.setText(f"Enregistré : {path}")

    def _connect_phone(self) -> None:
        self.mobile_server.start()
        if not self.mobile_server.url:
            QMessageBox.warning(self, tr(self.language, "connect_phone"), self.phone_status.text())
            return
        if self.pair_dialog is None:
            self.pair_dialog = PairingDialog(self.mobile_server, self)
            self.pair_dialog.finished.connect(lambda _: setattr(self, "pair_dialog", None))
        self.pair_dialog.show()
        self.pair_dialog.raise_()
        self.pair_dialog.activateWindow()
        self.disconnect_phone_button.setEnabled(True)
        self.camera_preview.setText(tr(self.language, "phone_waiting"))

    def _mobile_status(self, message: str) -> None:
        self.phone_status.setText(message)

    def _phone_connected(self, connected: bool) -> None:
        self.phone_is_connected = connected
        self.phone_status.setText(tr(self.language, "phone_connected") if connected else tr(self.language, "phone_offline"))
        if not connected:
            self.camera_preview.setPixmap(QPixmap())
            self.camera_preview.setText(tr(self.language, "phone_waiting"))

    def _camera_frame(self, image) -> None:
        self.controller.push_camera_frame(image)
        pixmap = QPixmap.fromImage(image).scaled(self.camera_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                  Qt.TransformationMode.SmoothTransformation)
        self.camera_preview.setPixmap(pixmap)

    def _audio_devices_ready(self, microphones: list[dict], loopbacks: list[dict]) -> None:
        self.microphone_combo.clear()
        self.system_combo.clear()
        self.microphone_combo.addItem(tr(self.language, "audio_disabled"), None)
        self.system_combo.addItem(tr(self.language, "audio_disabled"), None)
        for item in microphones:
            self.microphone_combo.addItem(item["name"], item["id"])
        for item in loopbacks:
            self.system_combo.addItem(item["name"], item["id"])
        saved = self.config.get("audio", {})
        for combo, key in ((self.microphone_combo, "microphone"), (self.system_combo, "system")):
            index = combo.findData(saved.get(key))
            if index >= 0:
                combo.setCurrentIndex(index)
        self.phone_mic_check.setChecked(bool(saved.get("phone", False)))
        gains = saved.get("gains", {})
        for slider, key in ((self.microphone_gain, "microphone"), (self.system_gain, "system"), (self.phone_gain, "phone")):
            slider.setValue(max(0, min(200, round(float(gains.get(key, 1.0)) * 100))))
        if not microphones and not loopbacks:
            self.audio_status.setText(tr(self.language, "audio_none"))

    def _audio_level(self, source: str, value: float) -> None:
        bar = {"microphone": self.microphone_level, "system": self.system_level, "phone": self.audio_level}.get(source)
        if bar:
            bar.setValue(max(0, min(100, int(value * 200))))

    def _audio_warning(self, message: str) -> None:
        self.audio_status.setText(message)

    def shutdown(self) -> None:
        self.mobile_server.stop()
        if self.usb_tasks:
            self.usb_pool.waitForDone(12000)

    def _failed(self, message: str) -> None:
        self.status.setText(tr(self.language, "status_failed"))
        QMessageBox.critical(self, tr(self.language, "capture_title"), message)
