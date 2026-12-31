"""Twitch RTMP output using the local FFmpeg installation."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from collections import deque
from typing import Any

import certifi

from harness.safety import redact
from voice.config import Settings


class TwitchStream:
    """Captures a screen rectangle with gdigrab and publishes RTMPS to Twitch.

    Video is always the Mox Studio window. Audio is silent by default; setting
    TWITCH_AUDIO_DEVICE to a DirectShow microphone name adds that microphone.
    (Browsing the machine's audio devices needs no shell and never leaves this app.)
    """

    def __init__(self, settings: Settings, runtime: Any) -> None:
        self.settings = settings
        self.runtime = runtime
        self.state = "offline"
        self.error = ""
        self.started_at: float | None = None
        self.bounds: dict | None = None
        self.process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._stopping = False
        self._log: deque[str] = deque(maxlen=24)
        self._secrets = [settings.twitch_stream_key, settings.llm_api_key, settings.token]
        self._last_activity = 0.0

    def _ffmpeg(self) -> str | None:
        return shutil.which("ffmpeg")

    @property
    def configured(self) -> bool:
        return bool(self.settings.twitch_stream_key and self._ffmpeg())

    def status(self) -> dict:
        return {
            "state": self.state,
            "available": self.configured,
            "hasKey": bool(self.settings.twitch_stream_key),
            "hasFfmpeg": bool(self._ffmpeg()),
            "hasAudio": bool(self.settings.twitch_audio_device),
            "audioDevice": self.settings.twitch_audio_device or "",
            "startedAt": self.started_at,
            "elapsedS": round(time.time() - self.started_at, 1) if self.started_at else 0,
            "error": self.error,
            "logTail": list(self._log)[-8:],
            "resolution": "1280x720",
            "fps": 30,
            "bitrate": self.settings.twitch_bitrate,
        }

    def _publish(self) -> None:
        self.runtime.publish("harness.stream", {"stream": self.status()})

    def _bufsize(self) -> str:
        m = re.match(r"^(\d+)k$", self.settings.twitch_bitrate.lower())
        return f"{int(m.group(1)) * 2}k" if m else "9000k"

    def _build_command(self, bounds: dict) -> list[str]:
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise RuntimeError("ffmpeg was not found on PATH")
        x = int(round(float(bounds["x"])))
        y = int(round(float(bounds["y"])))
        width = int(round(float(bounds["width"])))
        height = int(round(float(bounds["height"])))
        if (
            width < 640 or height < 400 or width > 3840 or height > 2160
            or x < -10000 or y < -10000
        ):
            raise ValueError("window bounds are not a usable capture rectangle")
        width -= width % 2
        height -= height % 2
        vf = (
            "scale=1280:720:force_original_aspect_ratio=decrease,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2:color=0x05080b,setsar=1,format=yuv420p"
        )
        cmd: list[str] = [
            ffmpeg, "-hide_banner", "-y", "-loglevel", "warning", "-nostats",
            "-f", "gdigrab", "-framerate", "30", "-draw_mouse", "0",
            "-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{width}x{height}", "-i", "desktop",
        ]
        if self.settings.twitch_audio_device:
            cmd += ["-f", "dshow", "-i", f"audio={self.settings.twitch_audio_device}"]
        else:
            cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        url = self.settings.twitch_rtmp_url.rstrip("/") + "/" + self.settings.twitch_stream_key
        # FFmpeg's Windows GnuTLS build has no default CA store, so RTMPS
        # otherwise fails with "Peer certificate failed verification". Pass
        # the CA bundle already installed for Python's HTTPS clients.
        ca_file = certifi.where()
        if not os.path.isfile(ca_file):
            raise RuntimeError("The TLS certificate bundle is missing; reinstall Mox's Python requirements.")
        cmd += [
            "-map", "0:v:0", "-map", "1:a:0", "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency",
            "-b:v", self.settings.twitch_bitrate, "-maxrate", self.settings.twitch_bitrate,
            "-bufsize", self._bufsize(), "-r", "30", "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
            "-f", "flv", "-ca_file", ca_file, url,
        ]
        return cmd

    async def _read_output(self, process: asyncio.subprocess.Process) -> None:
        try:
            while True:
                line = await process.stdout.readline()
                if not line:
                    break
                text = redact(line.decode("utf-8", "replace").strip(), self._secrets)
                if text:
                    self._log.append(text[:500])
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            pass
        if self.process is not process:
            return
        try:
            code = await process.wait()
        except Exception:  # noqa: BLE001
            code = -1
        if not self._stopping and self.state in {"starting", "live"}:
            self.state = "error"
            self.error = f"ffmpeg exited ({code}). " + (self._log[-1] if self._log else "Check FFmpeg output.")
            self.error = redact(self.error, self._secrets)
            self.started_at = None
            self.process = None
            self._publish()
            self.runtime._activity("system", "Studio", "stream", "Twitch stream stopped", self.error[:600], "error")

    async def start(self, bounds: dict | None) -> dict:
        if self.process is not None and self.process.returncode is None:
            return self.status()
        if not self.settings.twitch_stream_key:
            self.state = "offline"
            self.error = "No active TWITCH_STREAM_KEY in .env.local. Add it without a leading # (a # makes it a comment), then restart Mox."
            self._publish()
            return self.status()
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            self.state = "error"
            self.error = "FFmpeg was not found on PATH. Install FFmpeg 7+ and restart Mox."
            self._publish()
            return self.status()
        if not bounds:
            self.state = "error"
            self.error = "The Studio window bounds are not available yet. Resize the window or try again."
            self._publish()
            return self.status()
        try:
            cmd = self._build_command(bounds)
        except Exception as exc:  # noqa: BLE001
            self.state = "error"
            self.error = str(exc)[:500]
            self._publish()
            return self.status()
        self._stopping = False
        self.error = ""
        self._log.clear()
        self.bounds = {k: bounds[k] for k in ("x", "y", "width", "height") if k in bounds}
        try:
            self.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            self.state = "error"
            self.error = f"Could not launch FFmpeg: {exc}"[:500]
            self._publish()
            return self.status()
        self.state = "starting"
        self.started_at = time.time()
        self._publish()
        self._reader = asyncio.create_task(self._read_output(self.process), name="twitch-ffmpeg-output")
        await asyncio.sleep(1.4)
        if self.process is not None and self.process.returncode is None:
            self.state = "live"
            self._publish()
            self.runtime._activity(
                "system", "Studio", "stream", "Twitch is LIVE",
                f"Capturing Studio ({self.bounds['width']}×{self.bounds['height']} at {self.bounds['x']},{self.bounds['y']}) → 1280×720. "
                + ("Microphone audio on." if self.settings.twitch_audio_device else "Silent audio track (no microphone is being broadcast)."),
                "success",
            )
        return self.status()

    async def stop(self) -> dict:
        proc = self.process
        if proc is not None and proc.returncode is None:
            self._stopping = True
            # Ask FFmpeg to quit cleanly first so FLV/RTMP output is flushed.
            # If it does not react to 'q' on a pipe, fall back to terminate/kill.
            try:
                if proc.stdin is not None:
                    proc.stdin.write(b"q\n")
                    await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), timeout=3.5)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:  # noqa: BLE001
                    try:
                        killer = await asyncio.create_subprocess_exec(
                            "taskkill.exe", "/PID", str(proc.pid), "/T", "/F",
                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        await killer.wait()
                    except Exception:  # noqa: BLE001
                        try:
                            proc.kill()
                        except Exception:  # noqa: BLE001
                            pass
        self.process = None
        was_live = self.state in {"live", "starting"}
        self.state = "offline"
        self.started_at = None
        self.error = ""
        self._stopping = False
        self._publish()
        if was_live:
            self.runtime._activity("system", "Studio", "stream", "Twitch stopped", "The broadcast is offline.", "info")
        return self.status()

    async def update_bounds(self, bounds: dict | None) -> dict:
        """Restart the capture when the Studio window moves or resizes while live."""
        if self.state not in {"live", "starting"} or not bounds:
            return self.status()
        b = {k: bounds[k] for k in ("x", "y", "width", "height") if k in bounds}
        if b == self.bounds:
            return self.status()
        await self.stop()
        return await self.start(bounds)
