"""Real backend, real GPU speech models, synthetic microphone input.

Modes:
  --mode turn    one complete spoken turn
  --mode barge   start a second spoken utterance while Mox is talking

Usage: .venv\\Scripts\\python.exe scripts/e2e_voice.py --token TOKEN --mode turn
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import torchaudio
import websockets

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "probe"
os.environ["HF_HOME"] = str(ROOT / "data" / "hf")
os.environ["UV_CACHE_DIR"] = str(ROOT / "data" / "uv-cache")
FRAME = 512
FRAME_SECONDS = FRAME / 16000


def load_audio_16k(name: str, add_silence: float = 0.32) -> np.ndarray:
    audio, sr = sf.read(str(OUT / name), dtype="float32")
    wav = torch.from_numpy(audio).reshape(1, -1)
    if sr != 16000:
        wav = torchaudio.functional.resample(wav, sr, 16000)
    pcm = wav.squeeze(0).numpy()
    pcm = np.clip(pcm / max(1e-6, np.abs(pcm).max()) * 0.8, -0.95, 0.95).astype(np.float32)
    if add_silence:
        pcm = np.concatenate([np.zeros(int(16000 * add_silence), dtype=np.float32), pcm])
    return pcm


class Client:
    def __init__(self, ws, t0):
        self.ws = ws
        self.t0 = t0
        self.events: list[dict] = []
        self.audio: dict[int, bytearray] = {}
        self.assistant_parts: list[str] = []
        self.state = "boot"
        self.speech_begin_count = 0
        self.finals = 0
        self.metrics: list[dict] = []
        self.cancelled = 0

    def now_ms(self) -> float:
        return round((time.perf_counter() - self.t0) * 1000, 1)

    async def receive_one(self, raw=None) -> dict:
        if raw is None:
            raw = await self.ws.recv()
        if isinstance(raw, bytes):
            gen, length = struct.unpack_from("<II", raw, 0)
            assert length == len(raw) - 8, (length, len(raw))
            self.audio.setdefault(gen, bytearray()).extend(raw[8:])
            return {"type": "audio", "generation": gen, "bytes": length}
        e = json.loads(raw)
        e["_t"] = self.now_ms()
        self.events.append(e)
        typ = e.get("type")
        if typ == "assistant.delta":
            self.assistant_parts.append(e["text"])
        elif typ == "speech.begin":
            self.speech_begin_count += 1
        elif typ == "speech.cancel":
            self.cancelled += 1
        elif typ == "assistant.final":
            self.finals += 1
        elif typ == "turn.metrics":
            self.metrics.append(e["metrics"])
        if typ == "speech.end":
            await self.ws.send(json.dumps({"type": "playback.ended", "generation": e["generation"]}))
        if typ == "state":
            self.state = e.get("state")
        if typ in {"speech.begin", "speech.end", "speech.cancel", "assistant.final", "transcript.final", "turn.metrics", "error"}:
            clean = {k: v for k, v in e.items() if k not in {"type"}}
            print(f"{e['_t']:>8.0f}ms {typ}: {json.dumps(clean, ensure_ascii=False)[:520]}")
        if typ == "error":
            print("ERROR EVENT", e)
        return e


async def send_audio(ws, audio: np.ndarray, trailing_silence: float = 1.1, onset_cb=None) -> None:
    data = np.concatenate([audio, np.zeros(int(16000 * trailing_silence), dtype=np.float32)])
    pcm = (np.clip(data, -1, 1) * 32767).astype("<i2").tobytes()
    speech_seen = False
    for off in range(0, len(pcm), FRAME * 2):
        frame = pcm[off : off + FRAME * 2]
        # Report the onset of non-silence (the audio already includes its lead-in).
        if onset_cb is not None and not speech_seen:
            chunk = np.frombuffer(frame, dtype="<i2")
            if np.abs(chunk).max() > 600:
                speech_seen = True
                onset_cb(time.perf_counter())
        await ws.send(frame)
        await asyncio.sleep(FRAME_SECONDS)


async def wait_until(client: Client, predicate, timeout: float = 30.0) -> None:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        await client.receive_one()
        if predicate(client):
            return
    raise TimeoutError("timed out waiting for websocket state")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", default=os.environ.get("VOICE_ROOM_TOKEN", ""))
    ap.add_argument("--url", default="ws://127.0.0.1:8765/ws")
    ap.add_argument("--mode", choices=["turn", "barge"], default="turn")
    args = ap.parse_args()
    uri = args.url + (f"?token={args.token}" if args.token else "")

    user = load_audio_16k("user_question.wav")
    barge = load_audio_16k("user_interrupt.wav")
    t0 = time.perf_counter()
    report = {"mode": args.mode}

    async with websockets.connect(uri, max_size=8 * 1024 * 1024) as ws:
        client = Client(ws, t0)
        hello = json.loads(await ws.recv())
        print("hello:", hello.get("type"), hello.get("assistantName"), "startup_ms=", round(hello.get("startupMs", {}).get("total", 0)))
        await ws.send(json.dumps({"type": "listen.start"}))
        await wait_until(client, lambda c: c.state == "listening")

        first_sender = asyncio.create_task(send_audio(ws, user))
        await wait_until(client, lambda c: c.speech_begin_count >= 1, timeout=30)
        report["first_audio_at_ms"] = client.now_ms()

        if args.mode == "barge":
            onset = {"mono": None}

            def note_onset(mono):
                onset["mono"] = mono

            # Let Mox get a little way into the reply before interrupting.
            await asyncio.sleep(0.35)
            barge_sender = asyncio.create_task(send_audio(ws, barge, onset_cb=note_onset))
            cancel = None
            while cancel is None:
                e = await client.receive_one()
                if e.get("type") == "speech.cancel":
                    cancel = e
                if e.get("type") == "turn.metrics":
                    raise RuntimeError("Mox finished the first reply before the barge arrived")
            report["barge_onset_ms"] = round((onset["mono"] - t0) * 1000, 1) if onset["mono"] else None
            report["cancel_at_ms"] = cancel["_t"]
            report["stop_after_onset_ms"] = round(cancel["_t"] - report["barge_onset_ms"], 1) if report["barge_onset_ms"] is not None else None
            print("BARGE stop-after-speech-onset:", report["stop_after_onset_ms"], "ms", "reason=", cancel.get("reason"))
            await barge_sender
            # Now wait for the second reply to complete.
            if not any(m.get("turn") == 2 for m in client.metrics):
                while not any(m.get("turn") == 2 for m in client.metrics):
                    await client.receive_one()
            await first_sender
            report["turns"] = [m.get("turn") for m in client.metrics]
            report["interrupted_first"] = any(
                e.get("type") == "assistant.final" and e.get("interrupted") for e in client.events
            )
            report["second_reply"] = next(
                (e.get("text") for e in reversed(client.events) if e.get("type") == "assistant.final" and not e.get("interrupted")),
                "",
            )
        else:
            await first_sender
            # A tiny pause lets the endpoint fire after the trailing silence.
            while not client.metrics:
                await client.receive_one()
            await asyncio.sleep(0.05)
            try:
                while True:
                    await asyncio.wait_for(client.receive_one(), timeout=0.25)
            except asyncio.TimeoutError:
                pass
            report["reply"] = next((e.get("text", "") for e in client.events if e.get("type") == "assistant.final"), "")
            report["metrics"] = client.metrics[-1]

    (OUT / f"e2e_{args.mode}_events.json").write_text(json.dumps(client.events, ensure_ascii=False, indent=2), encoding="utf-8")
    for gen, pcm in client.audio.items():
        if pcm:
            sf.write(str(OUT / f"e2e_{args.mode}_reply_{gen}.wav"), np.frombuffer(bytes(pcm), dtype="<i2").astype(np.float32) / 32768.0, 24000)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    (OUT / f"e2e_{args.mode}_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved events/report under", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
