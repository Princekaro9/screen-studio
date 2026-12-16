"""Capture audio WASAPI pour microphone PC, boucle système et téléphone."""

from __future__ import annotations

import logging
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QRunnable, Signal, QThreadPool

LOG = logging.getLogger(__name__)
RATE = 48_000
BLOCK_FRAMES = 4_800


def enumerate_audio_devices() -> tuple[list[dict], list[dict]]:
    """Retourne les microphones physiques et les sorties Windows en loopback."""
    try:
        import soundcard as sc
        devices = sc.all_microphones(include_loopback=True)
        microphones, loopbacks, seen = [], [], set()
        for device in devices:
            identifier = str(device.id)
            if identifier in seen:
                continue
            seen.add(identifier)
            item = {"id": identifier, "name": str(device.name), "loopback": bool(device.isloopback)}
            (loopbacks if item["loopback"] else microphones).append(item)
        return microphones, loopbacks
    except Exception:
        LOG.exception("Énumération des périphériques audio impossible")
        return [], []


class DeviceScanSignals(QObject):
    finished = Signal(list, list)


class DeviceScanTask(QRunnable):
    def __init__(self) -> None:
        super().__init__()
        self.signals = DeviceScanSignals()

    def run(self) -> None:
        microphones, loopbacks = enumerate_audio_devices()
        self.signals.finished.emit(microphones, loopbacks)


def _encode_stream(ffmpeg: str, target: Path) -> subprocess.Popen:
    return subprocess.Popen([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le",
        "-ar", str(RATE), "-ac", "2", "-i", "pipe:0", "-vn", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", str(target)], stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _stereo_pcm(samples: np.ndarray, gain: float = 1.0) -> bytes:
    data = np.asarray(samples, dtype=np.float32)
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    return (np.clip(data * gain, -1.0, 1.0) * 32767).astype("<i2", copy=False).tobytes()


class DeviceAudioWorker(threading.Thread):
    def __init__(self, identifier: str, target: Path, ffmpeg: str, active: threading.Event,
                 stop: threading.Event, manager: "AudioCaptureManager", label: str) -> None:
        super().__init__(name=f"KaroAudio-{label}", daemon=True)
        self.identifier, self.target, self.ffmpeg = identifier, target, ffmpeg
        self.active, self.stop_event, self.manager, self.label = active, stop, manager, label
        self.error: str | None = None

    def run(self) -> None:
        process = None
        try:
            import soundcard as sc
            microphone = sc.get_microphone(self.identifier, include_loopback=True)
            process = _encode_stream(self.ffmpeg, self.target)
            with microphone.recorder(samplerate=RATE, blocksize=BLOCK_FRAMES) as recorder:
                while not self.stop_event.is_set():
                    samples = recorder.record(numframes=BLOCK_FRAMES)
                    if self.stop_event.is_set() or not self.active.is_set():
                        continue
                    self.manager.level_changed.emit(self.label, float(np.sqrt(np.mean(np.square(samples, dtype=np.float32)))))
                    if process.stdin:
                        process.stdin.write(_stereo_pcm(samples))
        except Exception as exc:
            self.error = str(exc)
            LOG.exception("Capture audio interrompue pour %s", self.label)
        finally:
            self._finish_process(process)

    def _finish_process(self, process: subprocess.Popen | None) -> None:
        if process is None:
            return
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            _, error = process.communicate(timeout=5)
            if process.returncode and not self.error:
                self.error = error.decode("utf-8", errors="replace")[-800:]
        except Exception as exc:
            self.error = self.error or str(exc)
            process.kill()
        if self.error:
            self.manager.error.emit(f"{self.label} : {self.error}")


class PhoneAudioWorker(threading.Thread):
    def __init__(self, target: Path, ffmpeg: str, active: threading.Event,
                 stop: threading.Event, manager: "AudioCaptureManager", initial_silence: float) -> None:
        super().__init__(name="KaroPhoneAudio", daemon=True)
        self.target, self.ffmpeg = target, ffmpeg
        self.active, self.stop_event, self.manager = active, stop, manager
        self.initial_silence = max(0.0, initial_silence)
        self.blocks: queue.Queue[bytes] = queue.Queue(maxsize=160)
        self.error: str | None = None

    def feed(self, pcm: bytes) -> None:
        if pcm:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            if samples.size:
                self.manager.level_changed.emit("phone", float(np.sqrt(np.mean(np.square(samples)))))
        try:
            self.blocks.put_nowait(pcm)
        except queue.Full:
            pass

    def run(self) -> None:
        process = None
        try:
            process = _encode_stream(self.ffmpeg, self.target)
            if self.initial_silence and process.stdin:
                remaining = int(self.initial_silence * RATE)
                while remaining and not self.stop_event.is_set():
                    frames = min(BLOCK_FRAMES, remaining)
                    process.stdin.write(bytes(frames * 4))
                    remaining -= frames
            while not self.stop_event.is_set():
                if not self.active.is_set():
                    self._clear_queue()
                    self.stop_event.wait(0.05)
                    continue
                try:
                    block = self.blocks.get(timeout=0.1)
                except queue.Empty:
                    continue
                if process.stdin:
                    process.stdin.write(block)
        except Exception as exc:
            self.error = str(exc)
            LOG.exception("Capture audio mobile interrompue")
        finally:
            DeviceAudioWorker._finish_process(self, process)

    def _clear_queue(self) -> None:
        while True:
            try:
                self.blocks.get_nowait()
            except queue.Empty:
                return


class AudioCaptureManager(QObject):
    """Capture les sources choisies, les met en pause avec la vidéo et les encode en AAC."""

    error = Signal(str)
    level_changed = Signal(str, float)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.ffmpeg = shutil.which("ffmpeg")
        self.session_dir: Path | None = None
        self.selected: dict[str, str | None] = {"microphone": None, "system": None}
        self.phone_enabled = False
        self.enabled_sources: list[str] = []
        self.gains = {"microphone": 1.0, "system": 1.0, "phone": 1.0}
        self.active = threading.Event()
        self.stop_event = threading.Event()
        self.workers: dict[str, threading.Thread] = {}
        self.paths: dict[str, Path] = {}
        self.started = False
        self.paused = False
        self.elapsed_provider = lambda: 0.0

    def configure(self, session_dir: Path, microphone_id: str | None, system_id: str | None,
                  phone_enabled: bool, gains: dict[str, float] | None = None,
                  elapsed_provider=None) -> None:
        self.session_dir = session_dir
        self.active = threading.Event()
        self.stop_event = threading.Event()
        self.workers = {}
        self.paths = {}
        self.started = False
        self.paused = False
        self.selected = {"microphone": microphone_id, "system": system_id}
        self.phone_enabled = phone_enabled
        if gains:
            self.gains = {**self.gains, **gains}
        if elapsed_provider:
            self.elapsed_provider = elapsed_provider

    def start_segment(self) -> None:
        if not self.ffmpeg or not self.session_dir:
            return
        self.active.set()
        self.paused = False
        if self.started:
            return
        self.started = True
        self.session_dir.mkdir(parents=True, exist_ok=True)
        for key, identifier in self.selected.items():
            if identifier:
                self._start_device(key, identifier)

    def _start_device(self, key: str, identifier: str) -> None:
        if not self.session_dir or key in self.workers:
            return
        target = self.session_dir / f"audio-{key}.m4a"
        self.paths[key] = target
        worker = DeviceAudioWorker(identifier, target, self.ffmpeg or "ffmpeg", self.active,
                                   self.stop_event, self, key)
        self.workers[key] = worker
        worker.start()

    def feed_phone_audio(self, pcm: bytes) -> None:
        if not self.phone_enabled or not self.active.is_set() or not self.session_dir or not pcm:
            return
        worker = self.workers.get("phone")
        if worker is None:
            worker = PhoneAudioWorker(self.session_dir / "audio-phone.m4a", self.ffmpeg or "ffmpeg",
                                      self.active, self.stop_event, self, self.elapsed_provider())
            self.paths["phone"] = worker.target
            self.workers["phone"] = worker
            worker.start()
        if isinstance(worker, PhoneAudioWorker):
            worker.feed(pcm)

    def pause(self) -> None:
        self.paused = True
        self.active.clear()

    def finalize(self) -> dict[str, Path]:
        self.active.clear()
        self.stop_event.set()
        for worker in self.workers.values():
            worker.join(timeout=7)
        valid = {}
        for key, path in self.paths.items():
            worker = self.workers.get(key)
            if path.exists() and path.stat().st_size > 1_000 and not getattr(worker, "error", None):
                valid[key] = path
        self.started = False
        return valid
