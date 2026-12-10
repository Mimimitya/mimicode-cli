from __future__ import annotations

import asyncio
import ctypes
import io
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional


class VoiceDictationEngine:
    """Offline voice recording & speech-to-text engine toggled via F8."""

    SAMPLE_RATE = 16000
    CHANNELS = 1

    def __init__(self) -> None:
        self._recording = False
        self._lock = threading.Lock()
        self._chunks: List[bytes] = []
        self._stream: Any = None
        self._mci_alias: Optional[str] = None
        self._mci_wav_path: Optional[Path] = None
        self._proc: Optional[subprocess.Popen] = None
        self._proc_wav_path: Optional[Path] = None
        self._start_ts: float = 0.0
        self._rms_level: float = 0.0
        self._stt_model: Any = None
        self._stt_lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        return self._recording

    @property
    def elapsed_sec(self) -> float:
        if not self._recording:
            return 0.0
        return max(0.0, time.perf_counter() - self._start_ts)

    @property
    def level(self) -> float:
        """Normalized 0.0..1.0 microphone volume level for UI meter."""
        return self._rms_level if self._recording else 0.0

    def start_recording(self) -> Dict[str, Any]:
        with self._lock:
            if self._recording:
                return {"ok": True, "backend": "active"}
            self._chunks = []
            self._rms_level = 0.0
            self._start_ts = time.perf_counter()

            # 1. Preferred: sounddevice (cross-platform, low-latency, live RMS meter)
            try:
                import sounddevice as sd  # type: ignore

                def _callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
                    raw = bytes(indata)
                    self._chunks.append(raw)
                    # Compute lightweight RMS level for live bar
                    if len(raw) >= 2:
                        step = max(2, (len(raw) // 64) * 2)
                        total = 0.0
                        count = 0
                        for i in range(0, len(raw) - 1, step):
                            val = int.from_bytes(raw[i : i + 2], "little", signed=True)
                            total += val * val
                            count += 1
                        if count:
                            rms = math.sqrt(total / count) / 12000.0
                            self._rms_level = min(1.0, rms)

                self._stream = sd.RawInputStream(
                    samplerate=self.SAMPLE_RATE,
                    channels=self.CHANNELS,
                    dtype="int16",
                    callback=_callback,
                )
                self._stream.start()
                self._recording = True
                return {"ok": True, "backend": "sounddevice"}
            except Exception as sd_err:
                self._stream = None
                last_err = str(sd_err)

            # 2. Windows native fallback via winmm MCI (zero pip dependencies)
            if os.name == "nt":
                try:
                    alias = f"mimi_rec_{int(time.time() * 1000)}"
                    winmm = ctypes.windll.winmm
                    mci = winmm.mciSendStringW
                    mci(f"open new type waveaudio alias {alias}", None, 0, None)
                    mci(
                        f"set {alias} time format ms bitspersample 16 channels 1 samplespersec {self.SAMPLE_RATE}",
                        None,
                        0,
                        None,
                    )
                    rc = mci(f"record {alias}", None, 0, None)
                    if rc == 0:
                        self._mci_alias = alias
                        self._mci_wav_path = Path(tempfile.gettempdir()) / f"{alias}.wav"
                        self._recording = True
                        return {"ok": True, "backend": "winmm"}
                except Exception as mci_err:
                    last_err = str(mci_err)

            # 3. Linux/macOS fallback via arecord or sox rec
            for tool, build_cmd in (
                ("arecord", lambda p: ["arecord", "-q", "-f", "S16_LE", "-r", str(self.SAMPLE_RATE), "-c", "1", str(p)]),
                ("rec", lambda p: ["rec", "-q", "-r", str(self.SAMPLE_RATE), "-c", "1", "-b", "16", str(p)]),
            ):
                if shutil.which(tool):
                    try:
                        wav_path = Path(tempfile.gettempdir()) / f"mimi_rec_{int(time.time() * 1000)}.wav"
                        self._proc = subprocess.Popen(
                            build_cmd(wav_path),
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        self._proc_wav_path = wav_path
                        self._recording = True
                        return {"ok": True, "backend": tool}
                    except Exception as p_err:
                        last_err = str(p_err)

            return {"ok": False, "error": f"Не удалось открыть микрофон: {last_err}"}

    def stop_recording_to_wav(self) -> Dict[str, Any]:
        with self._lock:
            if not self._recording:
                return {"ok": False, "error": "Запись не активна"}
            self._recording = False
            duration = max(0.0, time.perf_counter() - self._start_ts)
            self._rms_level = 0.0

            # Stop sounddevice stream
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
                pcm = b"".join(self._chunks)
                self._chunks = []
                if len(pcm) < 1600:
                    return {"ok": False, "error": "Запись слишком короткая"}
                wav_path = Path(tempfile.gettempdir()) / f"mimi_voice_{int(time.time() * 1000)}.wav"
                with wave.open(str(wav_path), "wb") as wf:
                    wf.setnchannels(self.CHANNELS)
                    wf.setsampwidth(2)
                    wf.setframerate(self.SAMPLE_RATE)
                    wf.writeframes(pcm)
                return {"ok": True, "wav_path": wav_path, "duration": round(duration, 2)}

            # Stop Windows MCI
            if self._mci_alias and self._mci_wav_path:
                alias = self._mci_alias
                wav_path = self._mci_wav_path
                self._mci_alias = None
                self._mci_wav_path = None
                try:
                    mci = ctypes.windll.winmm.mciSendStringW
                    mci(f"stop {alias}", None, 0, None)
                    mci(f'save {alias} "{wav_path}"', None, 0, None)
                    mci(f"close {alias}", None, 0, None)
                except Exception as exc:
                    return {"ok": False, "error": f"Ошибка сохранения аудио: {exc}"}
                if wav_path.exists() and wav_path.stat().st_size > 1000:
                    return {"ok": True, "wav_path": wav_path, "duration": round(duration, 2)}
                return {"ok": False, "error": "Пустая аудиозапись"}

            # Stop subprocess recorder
            if self._proc and self._proc_wav_path:
                proc = self._proc
                wav_path = self._proc_wav_path
                self._proc = None
                self._proc_wav_path = None
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                if wav_path.exists() and wav_path.stat().st_size > 1000:
                    return {"ok": True, "wav_path": wav_path, "duration": round(duration, 2)}
                return {"ok": False, "error": "Пустая аудиозапись"}

            return {"ok": False, "error": "Нет данных записи"}

    def _get_stt_model(self) -> Any:
        with self._stt_lock:
            if self._stt_model is not None:
                return self._stt_model
            from faster_whisper import WhisperModel  # type: ignore

            # Try CPU int8 directly first for rock-solid compatibility (no missing cuDNN DLL crash),
            # with small multilingual model (fast & accurate for Russian + English).
            model_size = os.environ.get("MIMICODE_VOICE_MODEL", "small").strip() or "small"
            try:
                self._stt_model = WhisperModel(model_size, device="cpu", compute_type="int8")
            except Exception:
                self._stt_model = WhisperModel("base", device="cpu", compute_type="int8")
            return self._stt_model

    def transcribe_wav_sync(self, wav_path: Path, language: Optional[str] = "ru") -> Dict[str, Any]:
        try:
            # 1. Local faster-whisper engine (offline, high accuracy for Russian + English)
            try:
                model = self._get_stt_model()
                segments, _info = model.transcribe(
                    str(wav_path),
                    language=language or None,
                    beam_size=3,
                    vad_filter=True,
                )
                text = " ".join(seg.text.strip() for seg in segments if seg.text and seg.text.strip()).strip()
                return {"ok": True, "text": text}
            except ImportError:
                pass
            except Exception as fw_err:
                last_err = str(fw_err)
            else:
                last_err = ""

            # 2. Fallback: Windows built-in System.Speech (if language pack installed)
            if os.name == "nt":
                ps = (
                    "Add-Type -AssemblyName System.Speech; "
                    "$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
                    "$r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
                    f"$r.SetInputToWaveFile('{str(wav_path)}'); "
                    "$res = $r.Recognize(); "
                    "if ($res) { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Write-Output $res.Text }"
                )
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps],
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                txt = proc.stdout.decode("utf-8", errors="replace").strip() if proc.stdout else ""
                if txt:
                    return {"ok": True, "text": txt}

            return {
                "ok": False,
                "error": last_err
                or "Не найден локальный движок распознавания речи. Установите: pip install sounddevice faster-whisper",
            }
        finally:
            try:
                if wav_path.exists():
                    wav_path.unlink()
            except Exception:
                pass

    async def stop_and_transcribe(self, language: Optional[str] = "ru") -> Dict[str, Any]:
        rec = self.stop_recording_to_wav()
        if not rec.get("ok"):
            return rec
        wav_path: Path = rec["wav_path"]
        res = await asyncio.to_thread(self.transcribe_wav_sync, wav_path, language)
        res["duration"] = rec.get("duration", 0.0)
        return res
