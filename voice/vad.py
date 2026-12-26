"""Streaming voice activity detection and utterance boundaries.

Silero works on 512-sample frames at 16 kHz (32 ms). We keep a small pre-roll so
the first phoneme isn't clipped, emit a start event as soon as speech is clear
enough to be a real barge-in, and only end an utterance after a configurable
trail of silence.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SpeechStart:
    probability: float
    frame_index: int


@dataclass(frozen=True)
class SpeechEnd:
    audio: np.ndarray
    duration_ms: int
    voiced_ms: int
    frame_count: int
    probability: float


class StreamingVAD:
    FRAME_MS = 32

    def __init__(
        self,
        threshold: float = 0.5,
        barge_threshold: float = 0.62,
        start_frames: int = 2,
        endpoint_silence_ms: int = 576,
        preroll_frames: int = 8,
        min_voiced_frames: int = 4,
        sample_rate: int = 16000,
        frame_samples: int = 512,
    ) -> None:
        from silero_vad import load_silero_vad

        self.model = load_silero_vad(onnx=True)
        self.threshold = float(threshold)
        self.barge_threshold = float(barge_threshold)
        self.start_frames = max(1, int(start_frames))
        self.end_frames = max(3, int(round(endpoint_silence_ms / self.FRAME_MS)))
        self.preroll_frames = max(1, int(preroll_frames))
        self.min_voiced_frames = max(1, int(min_voiced_frames))
        self.sample_rate = sample_rate
        self.frame_samples = frame_samples
        self.frame_index = 0
        self._reset_utterance()
        self._preroll: deque[np.ndarray] = deque(maxlen=self.preroll_frames)

    def _reset_utterance(self) -> None:
        self.in_speech = False
        self._above_run = 0
        self._below_run = 0
        self._frames: list[np.ndarray] = []
        self._voiced_frames = 0
        self._frames_since_voiced = 0
        self._last_prob = 0.0

    def reset(self) -> None:
        """Forget all audio state (after manual sleep / new conversation)."""
        self._reset_utterance()
        self._preroll.clear()
        self.model.reset_states()

    def snapshot_audio(self) -> np.ndarray:
        """Audio captured for the current utterance (for partial captions)."""
        if not self._frames:
            return np.zeros(0, dtype=np.float32)
        if self._below_run > 4:
            keep = max(0, len(self._frames) - (self._below_run - 4))
            frames = self._frames[:keep]
        else:
            frames = self._frames
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames).astype(np.float32, copy=False)

    def accept(
        self,
        frame: np.ndarray,
        *,
        assistant_active: bool = False,
        threshold_override: float | None = None,
    ) -> list[SpeechStart | SpeechEnd]:
        """Consume exactly one 32 ms frame and return zero or more events."""
        import torch

        arr = np.asarray(frame, dtype=np.float32).reshape(-1)
        if arr.size != self.frame_samples:
            raise ValueError(f"expected {self.frame_samples} samples, got {arr.size}")
        tensor = torch.from_numpy(arr).reshape(1, -1)
        with torch.no_grad():
            prob = float(self.model(tensor, self.sample_rate).item())
        self._last_prob = prob
        self.frame_index += 1
        events: list[SpeechStart | SpeechEnd] = []

        if not self.in_speech:
            self._preroll.append(arr.copy())
            threshold = self.barge_threshold if assistant_active else self.threshold
            if threshold_override is not None:
                threshold = threshold_override
            needed = self.start_frames + (1 if assistant_active else 0)
            if prob >= threshold:
                self._above_run += 1
            else:
                self._above_run = 0
            if self._above_run >= needed:
                self.in_speech = True
                self._frames = [f.copy() for f in self._preroll]
                self._voiced_frames = self._above_run
                self._below_run = 0
                self._frames_since_voiced = 0
                events.append(SpeechStart(probability=prob, frame_index=self.frame_index))
            return events

        # Inside an utterance.
        self._frames.append(arr.copy())
        if prob >= self.threshold:
            self._voiced_frames += 1
            self._below_run = 0
            self._frames_since_voiced = 0
        else:
            self._below_run += 1
            self._frames_since_voiced += 1

        if self._below_run >= self.end_frames:
            if self._voiced_frames >= self.min_voiced_frames:
                # Keep a touch of trailing silence but don't ship a long empty tail
                # to the recognizer.
                trim = max(0, self._below_run - 3)
                frames = self._frames[: len(self._frames) - trim] if trim else self._frames
                audio = np.concatenate(frames).astype(np.float32, copy=False)
                events.append(
                    SpeechEnd(
                        audio=audio,
                        duration_ms=len(audio) * 1000 // self.sample_rate,
                        voiced_ms=self._voiced_frames * self.FRAME_MS,
                        frame_count=len(frames),
                        probability=prob,
                    )
                )
            self._reset_utterance()
            self._preroll.clear()
            self.model.reset_states()
        return events

