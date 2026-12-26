"""Local speech models: Kokoro for voice, Whisper for ears."""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import MODEL_DIR, Settings

log = logging.getLogger("voice.inference")


@dataclass(frozen=True)
class TtsPiece:
    pcm: bytes
    sample_rate: int
    duration_ms: int
    text: str


def _enable_torch_cuda_dlls(torch_module: Any) -> None:
    """CTranslate2 needs cuBLAS/cuDNN; PyTorch's wheel already ships them."""
    torch_lib = Path(torch_module.__file__).resolve().parent / "lib"
    if torch_lib.is_dir():
        os.add_dll_directory(str(torch_lib))
        os.environ["PATH"] = str(torch_lib) + os.pathsep + os.environ.get("PATH", "")


class LocalSpeechModels:
    """Owns the GPU-resident local speech stack for the whole server process."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.tts_lock = threading.Lock()
        self.stt_lock = threading.Lock()
        self.partial_lock = threading.Lock()
        self.ready = False
        self.startup_ms: dict[str, float] = {}
        self.device_info: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        t_start = time.perf_counter()
        os.environ.setdefault("HF_HOME", str(MODEL_DIR))

        log.info("Importing torch / loading Kokoro")
        import torch

        t = time.perf_counter()
        # DLL dirs must be visible before CTranslate2 is imported.
        _enable_torch_cuda_dlls(torch)
        self.torch = torch
        self.device_info["torch"] = torch.__version__
        self.device_info["cuda"] = str(torch.cuda.is_available())
        if torch.cuda.is_available():
            self.device_info["gpu"] = torch.cuda.get_device_name(0)
        else:
            raise RuntimeError(
                "CUDA is not available to PyTorch. Mox's local voice stack expects the bundled "
                "CUDA wheel; run the setup script or check the GPU driver."
            )

        from kokoro import KPipeline

        self.tts = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")
        self.startup_ms["tts_load"] = (time.perf_counter() - t) * 1000
        self.device_info["tts"] = f"Kokoro-82M on {next(self.tts.model.parameters()).device}"

        log.info("Loading faster-whisper final model: %s", self.settings.stt_model)
        from faster_whisper import WhisperModel

        t = time.perf_counter()
        try:
            self.stt = WhisperModel(
                self.settings.stt_model,
                device=self.settings.stt_device,
                compute_type=self.settings.stt_compute_type,
            )
            self.stt_cuda = self.settings.stt_device == "cuda"
        except Exception as exc:  # noqa: BLE001
            log.warning("Whisper CUDA load failed, falling back to CPU int8: %s", exc)
            self.stt = WhisperModel(self.settings.stt_model, device="cpu", compute_type="int8")
            self.stt_cuda = False
        self.startup_ms["stt_load"] = (time.perf_counter() - t) * 1000

        self.partial_stt: WhisperModel | None = None
        if self.settings.use_partial_stt:
            log.info("Loading faster-whisper partial model: %s", self.settings.stt_partial_model)
            t = time.perf_counter()
            try:
                self.partial_stt = WhisperModel(
                    self.settings.stt_partial_model,
                    device="cuda" if self.stt_cuda else "cpu",
                    compute_type=self.settings.stt_compute_type if self.stt_cuda else "int8",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("Partial STT model unavailable (%s); partial captions are disabled", exc)
                self.partial_stt = None
            self.startup_ms["partial_stt_load"] = (time.perf_counter() - t) * 1000

        if self.settings.tts_warmup:
            t = time.perf_counter()
            try:
                warm = self.synthesize("Systems online. Ready when you are.", self.settings.tts_voice, self.settings.tts_speed)
                self.startup_ms["tts_warmup"] = (time.perf_counter() - t) * 1000
                log.info("TTS warmed up in %.0f ms (%d piece(s))", self.startup_ms["tts_warmup"], len(warm))
                # Warm the recognizers with our own generated speech, so the first real
                # utterance does not pay the lazy CUDA-kernel launch cost.
                t = time.perf_counter()
                import numpy as np
                import torchaudio

                pcm = b"".join(p.pcm for p in warm)
                audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
                wav = torch.from_numpy(audio).reshape(1, -1)
                wav16 = torchaudio.functional.resample(wav, self.settings.output_sample_rate, self.settings.input_sample_rate)
                self.transcribe(wav16.squeeze(0).numpy(), partial=False)
                if self.partial_stt is not None:
                    self.transcribe(wav16.squeeze(0).numpy(), partial=True)
                self.startup_ms["stt_warmup"] = (time.perf_counter() - t) * 1000
            except Exception as exc:  # noqa: BLE001
                log.warning("Warmup did not complete cleanly: %s", exc)

        self.startup_ms["total"] = (time.perf_counter() - t_start) * 1000
        self.ready = True
        log.info(
            "Local speech ready in %.1fs (%s)",
            self.startup_ms["total"] / 1000,
            ", ".join(f"{k}={v:.0f}ms" for k, v in self.startup_ms.items()),
        )

    def synthesize(self, text: str, voice: str, speed: float) -> list[TtsPiece]:
        """Generate all audio pieces for one short phrase, sequentially."""
        import numpy as np

        if voice not in self.settings.tts_voices:
            voice = self.settings.tts_voice
        speed = min(1.3, max(0.75, float(speed)))
        with self.tts_lock:
            results = list(self.tts(text, voice=voice, speed=speed, split_pattern=None))
        pieces: list[TtsPiece] = []
        with self.torch.inference_mode():
            for result in results:
                if result.audio is None:
                    continue
                arr = result.audio.detach().to("cpu", dtype=self.torch.float32).numpy()
                arr = np.clip(arr, -1.0, 1.0)
                pcm = (arr * 32767.0).astype("<i2").tobytes()
                if not pcm:
                    continue
                pieces.append(
                    TtsPiece(
                        pcm=pcm,
                        sample_rate=self.settings.output_sample_rate,
                        duration_ms=int(len(arr) / self.settings.output_sample_rate * 1000),
                        text=result.graphemes or text,
                    )
                )
        return pieces

    def transcribe(self, audio: "np.ndarray", partial: bool = False) -> str:
        """Transcribe 16k mono float32 audio. ``partial`` uses the small fast model."""
        import numpy as np

        arr = np.asarray(audio, dtype=np.float32)
        if arr.ndim > 1:
            arr = arr.reshape(-1)
        if arr.size < int(self.settings.input_sample_rate * 0.10):
            return ""
        if partial and self.partial_stt is not None:
            model, lock = self.partial_stt, self.partial_lock
        else:
            model, lock = self.stt, self.stt_lock
        with lock:
            segments, _info = model.transcribe(
                arr,
                language="en",
                beam_size=1,
                best_of=1,
                temperature=0.0,
                condition_on_previous_text=False,
                vad_filter=False,
                without_timestamps=True,
                no_speech_threshold=0.65,
            )
            text = " ".join(s.text.strip() for s in segments if s.text and s.text.strip())
        text = " ".join(text.split()).strip()
        # Whisper's stock silence hallucinations occasionally leak through even after VAD.
        low = text.lower().strip(" .!?,")
        if low in {
            "thank you for watching",
            "thanks for watching",
            "please subscribe",
            "thank you",
            "you",
            "bye",
            "bye bye",
            "okay",
        } and len(arr) < self.settings.input_sample_rate * 0.55:
            return ""
        return text

    def unload_models(self) -> None:
        """Best-effort release for tests / clean shutdown."""
        self.stt = None  # type: ignore[assignment]
        self.partial_stt = None
        self.tts = None  # type: ignore[assignment]
        if self.torch.cuda.is_available():
            self.torch.cuda.empty_cache()

