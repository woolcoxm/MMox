"""Generate a spoken test question with the local Kokoro stack."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["HF_HOME"] = str(ROOT / "data" / "hf")
os.environ["UV_CACHE_DIR"] = str(ROOT / "data" / "uv-cache")

import numpy as np
import soundfile as sf
from kokoro import KPipeline


def main() -> None:
    lines = {
        "user_question.wav": "Hey Mox, I just fixed that race condition. What should I check next?",
        "user_interrupt.wav": "Wait, hold on. What should I test first?",
    }
    out_dir = ROOT / "data" / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M")
    for filename, text in lines.items():
        pieces = [r.audio for r in pipe(text, voice="af_nova", speed=1.03, split_pattern=None) if r.audio is not None]
        audio = np.concatenate([p.detach().cpu().numpy().astype(np.float32) for p in pieces])
        out = out_dir / filename
        sf.write(out, audio, 24000)
        print(f"Wrote {out} ({len(audio) / 24000:.2f}s)")


if __name__ == "__main__":
    main()
