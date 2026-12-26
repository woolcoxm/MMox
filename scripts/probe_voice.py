"""Probe the two local speech models on this machine.

Run with:  .venv\\Scripts\\python.exe scripts\\probe_voice.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "probe"
os.environ["HF_HOME"] = str(ROOT / "data" / "hf")
os.environ["UV_CACHE_DIR"] = str(ROOT / "data" / "uv-cache")
OUT.mkdir(parents=True, exist_ok=True)


def enable_torch_cuda_dlls() -> None:
    """Make PyTorch's bundled CUDA DLLs discoverable by CTranslate2."""
    import torch

    torch_lib = Path(torch.__file__).resolve().parent / "lib"
    if torch_lib.is_dir():
        os.add_dll_directory(str(torch_lib))
        os.environ["PATH"] = str(torch_lib) + os.pathsep + os.environ.get("PATH", "")


def probe_tts() -> Path:
    import numpy as np
    import soundfile as sf
    from kokoro import KPipeline

    t0 = time.perf_counter()
    pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")
    print(f"TTS pipeline loaded in {(time.perf_counter() - t0) * 1000:.0f} ms")
    text = (
        "Hey. Glad you're here. I'm Mox — your new coding buddy. "
        "Tell me what we're building, and I'll jump in."
    )
    chosen = None
    for voice in ("af_heart", "af_nova", "bf_emma"):
        t0 = time.perf_counter()
        tts = pipe(text, voice=voice, speed=1.03)
        first = None
        pieces = []
        for result in tts:
            audio = result.audio
            if audio is None:
                continue
            if first is None:
                first = (time.perf_counter() - t0) * 1000
            arr = audio.detach().cpu().numpy().astype(np.float32)
            pieces.append(arr)
            print(
                f"  {voice}: chunk={len(arr) / 24000:.2f}s "
                f"at {(time.perf_counter() - t0) * 1000:.0f}ms"
            )
        joined = np.concatenate(pieces) if pieces else np.zeros(1, dtype=np.float32)
        elapsed = (time.perf_counter() - t0) * 1000
        print(
            f"TTS {voice}: first chunk {first:.0f}ms, total {elapsed:.0f}ms, "
            f"audio {len(joined) / 24000:.2f}s, RTF {elapsed / 1000 / (len(joined) / 24000):.2f}"
        )
        sf.write(OUT / f"hello_{voice}.wav", joined, 24000)
        if voice == "af_heart":
            chosen = joined.copy()
    return OUT / "hello_af_heart.wav"


def probe_stt(wav_path: Path) -> None:
    enable_torch_cuda_dlls()
    import torch
    import torchaudio
    import soundfile as sf
    from faster_whisper import WhisperModel

    data, sr = sf.read(str(wav_path), dtype="float32")
    waveform = torch.from_numpy(data).reshape(1, -1)
    if sr != 16000:
        waveform = torchaudio.functional.resample(waveform, sr, 16000)
    mono = waveform.squeeze(0).numpy()
    print(f"\nSTT probe: input {len(mono) / 16000:.2f}s, torch cuda={torch.cuda.is_available()}")

    for model_name in ("large-v3-turbo", "distil-small.en"):
        t0 = time.perf_counter()
        try:
            model = WhisperModel(model_name, device="cuda", compute_type="float16")
        except Exception as exc:  # noqa: BLE001
            print(f"STT {model_name} CUDA load failed: {type(exc).__name__}: {exc}")
            try:
                model = WhisperModel(model_name, device="cpu", compute_type="int8")
            except Exception as exc2:  # noqa: BLE001
                print(f"STT {model_name} CPU load failed: {type(exc2).__name__}: {exc2}")
                continue
        load_ms = (time.perf_counter() - t0) * 1000
        for i in range(2):
            t0 = time.perf_counter()
            segments, info = model.transcribe(mono, beam_size=1, language="en", vad_filter=False)
            text = " ".join(seg.text.strip() for seg in segments).strip()
            print(
                f"STT {model_name} run {i + 1}: load={load_ms:.0f}ms "
                f"infer={(time.perf_counter() - t0) * 1000:.0f}ms text={text!r}"
            )


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    wav = OUT / "hello_af_heart.wav"
    if which in ("all", "tts"):
        wav = probe_tts()
    if which in ("all", "stt"):
        probe_stt(wav)
