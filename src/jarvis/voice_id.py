"""Optional on-device speaker verification (Voice ID).

The feature extraction and the optional WeSpeaker ResNet34 model are based on
OpenUltron's Apache-2.0 implementation; this file was modified for JARVIS with
fail-closed decisions, bounded enrollment and an injectable local embedder.
See ``licenses/OpenUltron-NOTICE.txt`` and ``NOTICE``.
The model itself is CC BY 4.0; its attribution is retained in that notice.

This module intentionally has different failure semantics from a convenience
speaker detector: ``verify`` never guesses, and ``require_owner`` fails closed.
Voice ID is an additional signal, never a replacement for confirmation of a
critical action.
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
MODEL_URL = (
    "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM"
    "/resolve/main/voxceleb_resnet34_LM.onnx"
)
MODEL_SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"


class VoiceIDError(RuntimeError):
    """The voice model or enrolment data is unavailable or invalid."""


@dataclass(frozen=True)
class VoiceDecision:
    status: str  # match | different | disabled | not_enrolled | too_short | error
    score: float | None = None
    reason: str = ""

    @property
    def is_owner(self) -> bool:
        return self.status == "match"


@dataclass
class VoiceIDConfig:
    enabled: bool = False
    threshold: float = 0.55
    min_speech_seconds: float = 1.0
    min_enrollment_clips: int = 3


def _as_float_audio(audio: np.ndarray) -> np.ndarray:
    array = np.asarray(audio)
    if array.ndim != 1:
        raise ValueError("Audio must be a mono one-dimensional array")
    if array.size == 0:
        return array.astype(np.float32)
    if np.issubdtype(array.dtype, np.integer):
        array = array.astype(np.float32) / 32768.0
    else:
        array = array.astype(np.float32)
    if not np.isfinite(array).all():
        raise ValueError("Audio contains non-finite samples")
    return array


def speech_seconds(audio: np.ndarray) -> float:
    """Estimate non-silent duration using 20 ms RMS frames.

    This is only a quality gate, not a voice activity detection model.  Short
    clips are reported as ``too_short`` instead of being accepted by default.
    """
    array = _as_float_audio(audio)
    frame_size = int(SAMPLE_RATE * 0.02)
    usable = array[: array.size // frame_size * frame_size]
    if not usable.size:
        return 0.0
    frames = usable.reshape(-1, frame_size).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    if not rms.size or float(rms.max()) <= 0:
        return 0.0
    return float(np.count_nonzero(rms > 0.15 * float(rms.max())) * 0.02)


class VoiceID:
    """Enrol and verify a owner's voice without loading a model at import time.

    ``embedder`` is an injection point for tests or another local speaker model.
    It must accept a 16 kHz mono float array and return a finite vector.  Normal
    installations use the pinned ONNX model and CPU execution.
    """

    def __init__(
        self,
        data_dir: Path,
        config: VoiceIDConfig | None = None,
        *,
        embedder: Callable[[np.ndarray], np.ndarray] | None = None,
        model_path: Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.config = config or VoiceIDConfig()
        self.model_path = model_path or self.data_dir / "voiceid" / "voxceleb_resnet34_LM.onnx"
        self.voiceprint_path = self.data_dir / "voiceid" / "owner.npy"
        self._embedder = embedder
        self._session = None
        self._mel_bank_cache: np.ndarray | None = None
        self._owner_cache: np.ndarray | None = None
        self._owner_loaded = False

    @property
    def enrolled(self) -> bool:
        return self.voiceprint_path.is_file()

    @property
    def active(self) -> bool:
        return self.config.enabled and self.enrolled

    def _mel_bank(self) -> np.ndarray:
        if self._mel_bank_cache is not None:
            return self._mel_bank_cache

        def mel(frequency):
            return 1127.0 * np.log(1.0 + np.asarray(frequency) / 700.0)

        edges = np.linspace(mel(20.0), mel(SAMPLE_RATE / 2), 82)
        bins = mel(np.arange(256) * SAMPLE_RATE / 512)
        lo, mid, hi = edges[:-2, None], edges[1:-1, None], edges[2:, None]
        up = (bins - lo) / (mid - lo)
        down = (hi - bins) / (hi - mid)
        self._mel_bank_cache = np.maximum(0.0, np.minimum(up, down))
        return self._mel_bank_cache

    def fbank(self, audio: np.ndarray) -> np.ndarray:
        """Compute 80-band log-mel features for a 16 kHz mono clip."""
        array = _as_float_audio(audio)
        if array.size < 400:
            return np.empty((0, 80), dtype=np.float32)
        # Work in the same scaled domain as the upstream WeSpeaker example.
        x = array.astype(np.float64) * 32768.0
        frame_count = 1 + (len(x) - 400) // 160
        frames = x[np.arange(400)[None, :] + 160 * np.arange(frame_count)[:, None]]
        frames = frames - frames.mean(axis=1, keepdims=True)
        if frames.shape[1] > 1:
            frames[:, 1:] -= 0.97 * frames[:, :-1].copy()
        frames[:, 0] *= 0.03
        window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85
        power = np.abs(np.fft.rfft(frames * window, 512)) ** 2
        features = np.log(np.maximum(power[:, :256] @ self._mel_bank().T, 1.19e-7))
        return (features - features.mean(axis=0)).astype(np.float32)

    def _get_session(self):
        if self._embedder is not None:
            return None
        if self._session is not None:
            return self._session
        if not self.ensure_model():
            raise VoiceIDError("Local speaker model is not installed or failed checksum verification")
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise VoiceIDError(
                "onnxruntime is required for Voice ID; install the voice extra"
            ) from exc
        self._session = ort.InferenceSession(
            str(self.model_path), providers=["CPUExecutionProvider"]
        )
        return self._session

    def embed(self, audio: np.ndarray) -> np.ndarray:
        array = _as_float_audio(audio)
        if self._embedder is not None:
            vector = np.asarray(self._embedder(array), dtype=np.float32)
        else:
            session = self._get_session()
            if session is None:  # defensive: the injected branch is handled above
                raise VoiceIDError("No speaker embedder configured")
            features = self.fbank(array)
            if not features.shape[0]:
                raise VoiceIDError("Audio clip is too short for speaker embedding")
            vector = np.asarray(
                session.run(None, {"feats": features[None]})[0][0], dtype=np.float32
            )
        if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
            raise VoiceIDError("Speaker model returned an invalid embedding")
        norm = float(np.linalg.norm(vector))
        if norm <= 1e-9:
            raise VoiceIDError("Speaker model returned a zero embedding")
        return vector / norm

    def enroll(self, clips: Iterable[np.ndarray]) -> None:
        """Save the normalized mean voiceprint from several owner samples."""
        samples = list(clips)
        if len(samples) < self.config.min_enrollment_clips:
            raise ValueError(
                f"Нужно не менее {self.config.min_enrollment_clips} образцов голоса"
            )
        embeddings = []
        for clip in samples:
            if speech_seconds(clip) < self.config.min_speech_seconds:
                raise ValueError("Один из образцов слишком короткий или содержит тишину")
            embeddings.append(self.embed(clip))
        mean = np.mean(embeddings, axis=0)
        norm = float(np.linalg.norm(mean))
        if norm <= 1e-9:
            raise VoiceIDError("Не удалось построить голосовой образ")
        mean = (mean / norm).astype(np.float32)
        self.voiceprint_path.parent.mkdir(parents=True, exist_ok=True)
        # Write and replace atomically; never leave a half-written voiceprint.
        fd, temporary = tempfile.mkstemp(
            prefix="owner-", suffix=".npy", dir=self.voiceprint_path.parent
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                np.save(handle, mean, allow_pickle=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.voiceprint_path)
            try:
                self.voiceprint_path.chmod(0o600)
            except OSError:
                pass  # Windows ACLs are managed by the user profile
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self._owner_cache = mean
        self._owner_loaded = True

    def forget(self) -> bool:
        existed = self.enrolled
        self.voiceprint_path.unlink(missing_ok=True)
        self._owner_cache = None
        self._owner_loaded = False
        return existed

    def _owner(self) -> np.ndarray | None:
        if self._owner_loaded:
            return self._owner_cache
        if not self.enrolled:
            self._owner_cache = None
            self._owner_loaded = True
            return None
        try:
            value = np.load(self.voiceprint_path, allow_pickle=False)
            if value.ndim != 1 or not value.size or not np.isfinite(value).all():
                raise VoiceIDError("Voiceprint file is invalid")
            owner = value.astype(np.float32)
            norm = float(np.linalg.norm(owner))
            if norm <= 1e-9:
                raise VoiceIDError("Voiceprint file is invalid")
            # Enrollment stores a unit vector. Normalize again when loading so
            # a hand-edited file cannot turn a large norm into a false match.
            self._owner_cache = owner / norm
            self._owner_loaded = True
        except Exception as exc:
            self._owner_cache = None
            self._owner_loaded = False
            raise VoiceIDError("Не удалось прочитать зарегистрированный голос") from exc
        return self._owner_cache

    def ensure_model(self, *, download: bool = False) -> bool:
        """Ensure the optional model exists, with a pinned checksum if downloading."""
        if self._embedder is not None:
            return True
        if self.model_path.is_file():
            digest = hashlib.sha256()
            with self.model_path.open("rb") as cached:
                for chunk in iter(lambda: cached.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() == MODEL_SHA256:
                return True
            if not download:
                raise VoiceIDError("Cached speaker model checksum does not match")
            # An explicit model-install command may replace a damaged cache.
            # Verification without download remains fail-closed.
            self.model_path.unlink()
        if not download:
            return False
        try:
            import httpx
        except ImportError as exc:
            raise VoiceIDError("httpx is required to download the voice model") from exc
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.model_path.with_suffix(".part")
        try:
            with httpx.stream("GET", MODEL_URL, follow_redirects=True, timeout=120) as response:
                response.raise_for_status()
                digest = hashlib.sha256()
                with temporary.open("wb") as output:
                    for chunk in response.iter_bytes(131072):
                        if output.tell() > 100_000_000:
                            raise VoiceIDError("Speaker model is unexpectedly large")
                        digest.update(chunk)
                        output.write(chunk)
            if digest.hexdigest() != MODEL_SHA256:
                raise VoiceIDError("Speaker model checksum does not match")
            os.replace(temporary, self.model_path)
            return True
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def verify(self, audio: np.ndarray) -> VoiceDecision:
        """Return an explicit decision; never turn an error into an owner match."""
        if not self.config.enabled:
            return VoiceDecision("disabled", reason="Voice ID отключён")
        if not self.enrolled:
            return VoiceDecision("not_enrolled", reason="Голос владельца не зарегистрирован")
        try:
            if speech_seconds(audio) < self.config.min_speech_seconds:
                return VoiceDecision("too_short", reason="Запись слишком короткая для проверки")
            owner = self._owner()
            if owner is None:
                return VoiceDecision("not_enrolled")
            similarity = float(np.dot(self.embed(audio), owner))
            return VoiceDecision(
                "match" if similarity >= self.config.threshold else "different",
                score=similarity,
            )
        except Exception as exc:
            log.warning("Voice ID verification failed: %s", type(exc).__name__)
            return VoiceDecision("error", reason=str(exc))

    def require_owner(self, audio: np.ndarray) -> VoiceDecision:
        """Fail-closed check for actions where a wrong voice is unacceptable."""
        decision = self.verify(audio)
        if not decision.is_owner:
            raise VoiceIDError(decision.reason or f"Voice ID: {decision.status}")
        return decision


__all__ = [
    "MODEL_SHA256",
    "MODEL_URL",
    "SAMPLE_RATE",
    "VoiceDecision",
    "VoiceID",
    "VoiceIDConfig",
    "VoiceIDError",
    "speech_seconds",
]
