from __future__ import annotations

import queue
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

TARGET_RATE = 16000
TARGET_CHANNELS = 2
READ_FRAMES = 1024

_PORTAUDIO_LOCK = threading.RLock()


@dataclass
class AudioChunk:
    speaker: str
    start_s: float
    end_s: float
    samples: np.ndarray


def resample_to_16k_mono(pcm_bytes: bytes, src_rate: int, src_channels: int) -> np.ndarray:
    if not pcm_bytes:
        return np.empty(0, dtype=np.float32)
    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if src_channels > 1:
        usable = (samples.size // src_channels) * src_channels
        if usable == 0:
            return np.empty(0, dtype=np.float32)
        samples = samples[:usable].reshape(-1, src_channels).mean(axis=1)
    if src_rate == TARGET_RATE or samples.size == 0:
        return samples.astype(np.float32, copy=False)
    out_len = max(1, int(round(samples.size * (TARGET_RATE / float(src_rate)))))
    src_idx = np.linspace(0.0, float(samples.size - 1), num=samples.size, dtype=np.float64)
    dst_idx = np.linspace(0.0, float(samples.size - 1), num=out_len, dtype=np.float64)
    return np.interp(dst_idx, src_idx, samples).astype(np.float32)


def compute_rms(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    val = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32))))
    return min(1.0, max(0.0, val * 4.0))


def list_audio_devices() -> dict[str, list[dict[str, Any]]]:
    mics: list[dict[str, Any]] = []
    loopbacks: list[dict[str, Any]] = []
    try:
        import pyaudiowpatch as pyaudio
    except Exception:
        return {"mics": mics, "loopbacks": loopbacks}

    with _PORTAUDIO_LOCK:
        pa = pyaudio.PyAudio()
        try:
            count = pa.get_device_count()
            for idx in range(count):
                try:
                    info = pa.get_device_info_by_index(idx)
                except Exception:
                    continue
                if info.get("isLoopbackDevice"):
                    continue
                if int(info.get("maxInputChannels") or 0) > 0:
                    mics.append(
                        {
                            "index": int(info["index"]),
                            "name": str(info.get("name") or f"Mic {idx}"),
                            "channels": int(info.get("maxInputChannels") or 1),
                            "rate": int(info.get("defaultSampleRate") or 48000),
                        }
                    )
            for info in pa.get_loopback_device_info_generator():
                loopbacks.append(
                    {
                        "index": int(info["index"]),
                        "name": str(info.get("name") or f"Loopback {info['index']}"),
                        "channels": int(info.get("maxInputChannels") or 2),
                        "rate": int(info.get("defaultSampleRate") or 48000),
                    }
                )
        finally:
            pa.terminate()
    return {"mics": mics, "loopbacks": loopbacks}


def _resolve_default_devices(pa: Any, mic_index: int | None, loopback_index: int | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    mic_info: dict[str, Any] | None = None
    loop_info: dict[str, Any] | None = None

    if mic_index is not None:
        try:
            cand = pa.get_device_info_by_index(int(mic_index))
            if int(cand.get("maxInputChannels") or 0) > 0 and not cand.get("isLoopbackDevice"):
                mic_info = cand
        except Exception:
            mic_info = None
    if mic_info is None:
        try:
            mic_info = pa.get_default_input_device_info()
        except Exception:
            mic_info = None

    if loopback_index is not None:
        try:
            cand = pa.get_device_info_by_index(int(loopback_index))
            if cand.get("isLoopbackDevice"):
                loop_info = cand
        except Exception:
            loop_info = None
    if loop_info is None:
        try:
            loop_info = pa.get_default_wasapi_loopback()
        except Exception:
            try:
                for info in pa.get_loopback_device_info_generator():
                    loop_info = info
                    break
            except Exception:
                loop_info = None

    return mic_info, loop_info


class _ChannelBuffer:
    def __init__(self) -> None:
        self._chunks: deque[np.ndarray] = deque()
        self._size = 0
        self._lock = threading.Lock()

    def push(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        with self._lock:
            self._chunks.append(samples)
            self._size += int(samples.size)

    def available(self) -> int:
        with self._lock:
            return self._size

    def pop(self, n: int) -> np.ndarray:
        if n <= 0:
            return np.empty(0, dtype=np.float32)
        with self._lock:
            if self._size == 0:
                return np.zeros(n, dtype=np.float32)
            parts: list[np.ndarray] = []
            need = n
            while need > 0 and self._chunks:
                head = self._chunks[0]
                if head.size <= need:
                    parts.append(head)
                    self._chunks.popleft()
                    self._size -= int(head.size)
                    need -= int(head.size)
                else:
                    parts.append(head[:need])
                    self._chunks[0] = head[need:]
                    self._size -= need
                    need = 0
            if need > 0:
                parts.append(np.zeros(need, dtype=np.float32))
            return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._size = 0


class AudioCapture:
    def __init__(
        self,
        wav_path: Path,
        chunk_queue: queue.Queue[AudioChunk],
        *,
        mic_device_index: int | None = None,
        loopback_device_index: int | None = None,
        chunk_seconds: float = 4.0,
        mic_gain: float = 1.0,
    ) -> None:
        self.wav_path = Path(wav_path)
        self.chunk_queue = chunk_queue
        self.mic_device_index = mic_device_index
        self.loopback_device_index = loopback_device_index
        self.chunk_samples = max(TARGET_RATE, int(float(chunk_seconds) * TARGET_RATE))
        self._mic_gain = max(0.5, min(10.0, float(mic_gain)))

        self._stop_event = threading.Event()
        self._paused = False
        self._state_lock = threading.Lock()
        self._pa: Any = None
        self._threads: list[threading.Thread] = []
        self._wav: wave.Wave_write | None = None

        self._mic_wav_buf = _ChannelBuffer()
        self._loop_wav_buf = _ChannelBuffer()
        self._mic_active = False
        self._loop_active = False

        self._mic_level = 0.0
        self._loop_level = 0.0
        self._active_elapsed_s = 0.0
        self._last_tick = 0.0
        self.errors: list[str] = []

    def set_mic_gain(self, gain: float) -> None:
        with self._state_lock:
            self._mic_gain = max(0.5, min(10.0, float(gain)))

    def get_levels(self) -> dict[str, float]:
        with self._state_lock:
            return {"mic": round(self._mic_level, 4), "loopback": round(self._loop_level, 4)}

    def _set_level(self, speaker: str, rms: float) -> None:
        with self._state_lock:
            if speaker == "You":
                self._mic_level = self._mic_level * 0.55 + rms * 0.45
            else:
                self._loop_level = self._loop_level * 0.55 + rms * 0.45

    def _current_elapsed(self) -> float:
        with self._state_lock:
            if self._paused or self._last_tick == 0.0:
                return self._active_elapsed_s
            return self._active_elapsed_s + max(0.0, time.monotonic() - self._last_tick)

    def pause(self) -> None:
        with self._state_lock:
            if not self._paused:
                now = time.monotonic()
                if self._last_tick:
                    self._active_elapsed_s += max(0.0, now - self._last_tick)
                self._last_tick = 0.0
                self._paused = True
                self._mic_level = 0.0
                self._loop_level = 0.0

    def resume(self) -> None:
        with self._state_lock:
            if self._paused:
                self._paused = False
                self._last_tick = time.monotonic()

    def _emit_chunk(self, speaker: str, start_s: float, end_s: float, samples: np.ndarray) -> None:
        if samples.size < int(TARGET_RATE * 0.35):
            return
        chunk = AudioChunk(speaker=speaker, start_s=start_s, end_s=end_s, samples=samples.copy())
        try:
            self.chunk_queue.put_nowait(chunk)
        except queue.Full:
            try:
                self.chunk_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.chunk_queue.put_nowait(chunk)
            except queue.Full:
                pass

    def _capture_worker(self, speaker: str, info: dict[str, Any], wav_buf: _ChannelBuffer) -> None:
        import pyaudiowpatch as pyaudio

        dev_index = int(info["index"])
        rate = int(info.get("defaultSampleRate") or 48000)
        channels = max(1, int(info.get("maxInputChannels") or 1))
        stream = None
        pending: list[np.ndarray] = []
        pending_len = 0
        chunk_start_s = self._current_elapsed()

        try:
            with _PORTAUDIO_LOCK:
                stream = self._pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=dev_index,
                    frames_per_buffer=READ_FRAMES,
                )
            while not self._stop_event.is_set():
                try:
                    raw = stream.read(READ_FRAMES, exception_on_overflow=False)
                except Exception as exc:
                    self.errors.append(f"{speaker} stream read error: {exc}")
                    break
                with self._state_lock:
                    paused = self._paused
                if paused:
                    pending.clear()
                    pending_len = 0
                    chunk_start_s = self._current_elapsed()
                    continue
                mono = resample_to_16k_mono(raw, rate, channels)
                if mono.size == 0:
                    continue
                if speaker == "You":
                    with self._state_lock:
                        gain = self._mic_gain
                    if gain != 1.0:
                        mono = np.clip(mono * gain, -1.0, 1.0).astype(np.float32, copy=False)
                self._set_level(speaker, compute_rms(mono))
                wav_buf.push(mono)
                if pending_len == 0:
                    chunk_start_s = max(0.0, self._current_elapsed() - (mono.size / TARGET_RATE))
                pending.append(mono)
                pending_len += int(mono.size)
                if pending_len >= self.chunk_samples:
                    merged = np.concatenate(pending)
                    pending = []
                    pending_len = 0
                    end_s = max(chunk_start_s + 0.1, chunk_start_s + (merged.size / TARGET_RATE))
                    self._emit_chunk(speaker, chunk_start_s, end_s, merged)
                    chunk_start_s = end_s
        except Exception as exc:
            self.errors.append(f"{speaker} device open failed: {exc}")
        finally:
            if pending and pending_len >= int(TARGET_RATE * 0.4):
                merged = np.concatenate(pending)
                end_s = max(chunk_start_s + 0.1, chunk_start_s + (merged.size / TARGET_RATE))
                self._emit_chunk(speaker, chunk_start_s, end_s, merged)
            if stream is not None:
                with _PORTAUDIO_LOCK:
                    try:
                        stream.stop_stream()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass

    def _wav_writer_worker(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(0.1)
            self._flush_wav(final=False)
        self._flush_wav(final=True)

    def _flush_wav(self, *, final: bool) -> None:
        if self._wav is None:
            return
        mic_avail = self._mic_wav_buf.available()
        loop_avail = self._loop_wav_buf.available()
        if final:
            n = max(mic_avail, loop_avail)
        else:
            if self._mic_active and self._loop_active:
                n = min(mic_avail, loop_avail)
            elif self._mic_active:
                n = mic_avail
            else:
                n = loop_avail
        if n <= 0:
            return
        left = self._mic_wav_buf.pop(n)
        right = self._loop_wav_buf.pop(n)
        stereo = np.stack((left, right), axis=1)
        pcm = np.clip(stereo * 32767.0, -32768.0, 32767.0).astype(np.int16)
        self._wav.writeframes(pcm.tobytes())

    def start(self) -> dict[str, Any]:
        import pyaudiowpatch as pyaudio

        self.wav_path.parent.mkdir(parents=True, exist_ok=True)
        with _PORTAUDIO_LOCK:
            self._pa = pyaudio.PyAudio()
            mic_info, loop_info = _resolve_default_devices(self._pa, self.mic_device_index, self.loopback_device_index)
            if mic_info is None and loop_info is None:
                self._pa.terminate()
                self._pa = None
                raise RuntimeError("No microphone or WASAPI loopback audio device found")

        wav = wave.open(str(self.wav_path), "wb")
        wav.setnchannels(TARGET_CHANNELS)
        wav.setsampwidth(2)
        wav.setframerate(TARGET_RATE)
        self._wav = wav

        self._stop_event.clear()
        with self._state_lock:
            self._paused = False
            self._active_elapsed_s = 0.0
            self._last_tick = time.monotonic()

        self._mic_active = mic_info is not None
        self._loop_active = loop_info is not None

        if mic_info is not None:
            t_mic = threading.Thread(
                target=self._capture_worker,
                args=("You", mic_info, self._mic_wav_buf),
                name="meetnotes-mic",
                daemon=True,
            )
            self._threads.append(t_mic)
            t_mic.start()

        if loop_info is not None:
            t_loop = threading.Thread(
                target=self._capture_worker,
                args=("Others", loop_info, self._loop_wav_buf),
                name="meetnotes-loopback",
                daemon=True,
            )
            self._threads.append(t_loop)
            t_loop.start()

        t_wav = threading.Thread(target=self._wav_writer_worker, name="meetnotes-wav", daemon=True)
        self._threads.append(t_wav)
        t_wav.start()

        return {
            "mic": mic_info.get("name") if mic_info else None,
            "loopback": loop_info.get("name") if loop_info else None,
            "wav_path": str(self.wav_path),
        }

    def stop(self) -> None:
        self._stop_event.set()
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=3.0)
        self._threads.clear()
        if self._wav is not None:
            try:
                self._wav.close()
            except Exception:
                pass
            self._wav = None
        if self._pa is not None:
            with _PORTAUDIO_LOCK:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
        with self._state_lock:
            self._mic_level = 0.0
            self._loop_level = 0.0


class AudioLevelMonitor:
    def __init__(
        self,
        *,
        mic_device_index: int | None = None,
        loopback_device_index: int | None = None,
        mic_gain: float = 1.0,
        on_levels: Any = None,
    ) -> None:
        self.mic_device_index = mic_device_index
        self.loopback_device_index = loopback_device_index
        self._mic_gain = max(0.5, min(10.0, float(mic_gain)))
        self._on_levels = on_levels
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._pa: Any = None
        self._threads: list[threading.Thread] = []
        self._mic_level = 0.0
        self._loop_level = 0.0

    def set_mic_gain(self, gain: float) -> None:
        with self._lock:
            self._mic_gain = max(0.5, min(10.0, float(gain)))

    def is_running(self) -> bool:
        return bool(self._threads) and not self._stop_event.is_set()

    def get_levels(self) -> dict[str, float]:
        with self._lock:
            return {"mic": round(self._mic_level, 4), "loopback": round(self._loop_level, 4)}

    def _set_level(self, kind: str, rms: float) -> None:
        with self._lock:
            if kind == "mic":
                self._mic_level = self._mic_level * 0.55 + rms * 0.45
            else:
                self._loop_level = self._loop_level * 0.55 + rms * 0.45

    def _worker(self, kind: str, info: dict[str, Any]) -> None:
        import pyaudiowpatch as pyaudio

        dev_index = int(info["index"])
        rate = int(info.get("defaultSampleRate") or 48000)
        channels = max(1, int(info.get("maxInputChannels") or 1))
        stream = None
        try:
            with _PORTAUDIO_LOCK:
                stream = self._pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=rate,
                    input=True,
                    input_device_index=dev_index,
                    frames_per_buffer=READ_FRAMES,
                )
            while not self._stop_event.is_set():
                try:
                    raw = stream.read(READ_FRAMES, exception_on_overflow=False)
                except Exception:
                    break
                mono = resample_to_16k_mono(raw, rate, channels)
                if mono.size:
                    if kind == "mic":
                        with self._lock:
                            gain = self._mic_gain
                        if gain != 1.0:
                            mono = np.clip(mono * gain, -1.0, 1.0).astype(np.float32, copy=False)
                    self._set_level(kind, compute_rms(mono))
        except Exception:
            pass
        finally:
            if stream is not None:
                with _PORTAUDIO_LOCK:
                    try:
                        stream.stop_stream()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass

    def _emit_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._on_levels is not None:
                try:
                    self._on_levels(self.get_levels())
                except Exception:
                    pass
            self._stop_event.wait(timeout=0.08)
        if self._on_levels is not None:
            try:
                self._on_levels({"mic": 0.0, "loopback": 0.0})
            except Exception:
                pass

    def start(self) -> None:
        import pyaudiowpatch as pyaudio

        self._stop_event.clear()
        with _PORTAUDIO_LOCK:
            self._pa = pyaudio.PyAudio()
            mic_info, loop_info = _resolve_default_devices(self._pa, self.mic_device_index, self.loopback_device_index)
            if mic_info is None and loop_info is None:
                self._pa.terminate()
                self._pa = None
                raise RuntimeError("No microphone or loopback device found")
        if mic_info is not None:
            t = threading.Thread(target=self._worker, args=("mic", mic_info), name="meetnotes-mon-mic", daemon=True)
            self._threads.append(t)
            t.start()
        if loop_info is not None:
            t = threading.Thread(target=self._worker, args=("loopback", loop_info), name="meetnotes-mon-lb", daemon=True)
            self._threads.append(t)
            t.start()
        t_emit = threading.Thread(target=self._emit_loop, name="meetnotes-mon-emit", daemon=True)
        self._threads.append(t_emit)
        t_emit.start()

    def stop(self) -> None:
        self._stop_event.set()
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=2.0)
        self._threads.clear()
        if self._pa is not None:
            with _PORTAUDIO_LOCK:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
        with self._lock:
            self._mic_level = 0.0
            self._loop_level = 0.0
