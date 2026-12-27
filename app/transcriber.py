from __future__ import annotations

import gc
import threading
from typing import Any

import numpy as np

from app.context_builder import format_glossary_for_whisper

AVAILABLE_WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3", "turbo"]


class Transcriber:
    def __init__(
        self,
        model_name: str = "turbo",
        device: str = "cuda",
        compute_type: str = "float16",
        language: str = "en",
        vad_enabled: bool = True,
        vad_threshold: float = 0.5,
        silence_rms_threshold: float = 0.001,
    ) -> None:
        self.model_name = model_name or "turbo"
        self.requested_device = device or "cuda"
        self.requested_compute = compute_type or "float16"
        self.language = (language or "en").strip().lower()
        self.vad_enabled = bool(vad_enabled)
        self.vad_threshold = float(vad_threshold)
        self.silence_rms_threshold = float(silence_rms_threshold)

        self._lock = threading.RLock()
        self._model: Any = None
        self._loaded_model: str | None = None
        self._actual_device: str = self.requested_device
        self._actual_compute: str = self.requested_compute
        self._fallback_reason: str = ""

    def configure(
        self,
        *,
        model_name: str,
        device: str,
        compute_type: str,
        vad_enabled: bool,
        vad_threshold: float,
        language: str = "en",
    ) -> None:
        with self._lock:
            needs_reload = (
                model_name != self.model_name
                or device != self.requested_device
                or compute_type != self.requested_compute
            )
            self.model_name = model_name or "turbo"
            self.requested_device = device or "cuda"
            self.requested_compute = compute_type or "float16"
            self.language = (language or "en").strip().lower()
            self.vad_enabled = bool(vad_enabled)
            self.vad_threshold = float(vad_threshold)
            if needs_reload and self._model is not None:
                self.unload()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "device": self._actual_device,
                "compute_type": self._actual_compute,
                "loaded_model": self._loaded_model,
                "available_models": list(AVAILABLE_WHISPER_MODELS),
                "fallback_reason": self._fallback_reason,
            }

    def ensure_loaded(self) -> Any:
        with self._lock:
            if self._model is not None and self._loaded_model == self.model_name:
                return self._model
            from faster_whisper import WhisperModel

            self._fallback_reason = ""
            try:
                self._model = WhisperModel(
                    self.model_name,
                    device=self.requested_device,
                    compute_type=self.requested_compute,
                )
                self._actual_device = self.requested_device
                self._actual_compute = self.requested_compute
            except Exception as exc:
                if self.requested_device != "cpu":
                    self._fallback_reason = f"CUDA init failed, fell back to CPU int8: {exc}"
                    self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
                    self._actual_device = "cpu"
                    self._actual_compute = "int8"
                else:
                    raise
            self._loaded_model = self.model_name
            return self._model

    def unload(self) -> None:
        with self._lock:
            self._model = None
            self._loaded_model = None
        gc.collect()

    def transcribe(
        self,
        samples: np.ndarray,
        *,
        glossary_text: str = "",
        language: str | None = None,
    ) -> str:
        if samples is None or samples.size == 0:
            return ""
        audio = np.asarray(samples, dtype=np.float32)
        rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float32))))
        if rms < self.silence_rms_threshold:
            return ""

        prompt = format_glossary_for_whisper(glossary_text) if glossary_text else ""
        with self._lock:
            model = self.ensure_loaded()
            kwargs: dict[str, Any] = {
                "beam_size": 3,
                "condition_on_previous_text": False,
                "vad_filter": self.vad_enabled,
            }
            if self.vad_enabled:
                kwargs["vad_parameters"] = {
                    "threshold": self.vad_threshold,
                    "min_silence_duration_ms": 500,
                }
            if prompt:
                kwargs["initial_prompt"] = prompt
            effective_lang = language if language is not None else self.language
            if effective_lang and effective_lang.lower() != "auto":
                kwargs["language"] = effective_lang.lower()

            segments, _info = model.transcribe(audio, **kwargs)
            parts = [seg.text.strip() for seg in segments if seg.text and seg.text.strip()]
            return " ".join(parts).strip()
