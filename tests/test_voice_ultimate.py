from __future__ import annotations

import wave
import io

import numpy as np
import pytest

from jarvis.voice_id import VoiceID, VoiceIDConfig, VoiceIDError
from jarvis.voice_runtime import frames_to_wav, rms, split_wake_word


def test_wake_word_and_pcm_helpers():
    assert split_wake_word("Hey Jarvis, what time is it") == (True, "what time is it")
    assert split_wake_word("Джарвис, включи музыку") == (True, "включи музыку")
    assert split_wake_word("jarvislike song") == (False, "")
    wav = frames_to_wav([b"\x01\x00" * 160])
    with wave.open(io.BytesIO(wav), "rb") as reader:
        assert reader.getframerate() == 16000
        assert reader.getnchannels() == 1
    assert rms(b"\x00\x00" * 160) == 0


def test_voice_id_is_optional_and_fail_closed(tmp_path):
    config = VoiceIDConfig(
        enabled=True, threshold=0.5, min_speech_seconds=0.1, min_enrollment_clips=3
    )

    def embedder(audio):
        return np.array([1.0, 0.0]) if float(np.mean(audio)) >= 0 else np.array([0.0, 1.0])

    identifier = VoiceID(tmp_path, config, embedder=embedder)
    clip = np.full(16000, 0.1, dtype=np.float32)
    identifier.enroll([clip, clip, clip])
    assert identifier.verify(clip).is_owner
    assert not identifier.verify(-clip).is_owner
    with pytest.raises(VoiceIDError):
        VoiceID(tmp_path / "other", config).require_owner(clip)
