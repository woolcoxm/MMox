"""FastAPI host for Mox's local real-time voice session."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import struct
import sys
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from harness.agents import HarnessError, HarnessRuntime

from .config import ROOT, Settings, load_environment
from .inference import LocalSpeechModels
from .session import VoiceSession

log = logging.getLogger("voice.server")


async def _accept_socket(websocket: WebSocket, settings: Settings) -> bool:
    """Accept a token-authenticated websocket (subprotocol preferred, query fallback)."""
    offered = [p.strip() for p in websocket.headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
    supplied = websocket.query_params.get("token", "")
    selected_protocol = None
    if settings.token:
        token_protocol = next((p for p in offered if p.startswith("mox-token.")), "")
        if token_protocol:
            supplied = token_protocol[len("mox-token."):]
            selected_protocol = "mox-v1"
        if not hmac.compare_digest(supplied, settings.token):
            await websocket.close(code=4401)
            return False
        await websocket.accept(subprotocol=selected_protocol)
    else:
        await websocket.accept(subprotocol="mox-v1" if "mox-v1" in offered else None)
    return True


class WSConnection:
    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self._lock = asyncio.Lock()

    async def send_json(self, payload: dict) -> None:
        async with self._lock:
            await self.websocket.send_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    async def send_audio(self, generation: int, pcm: bytes) -> None:
        # Binary format: <uint32 generation><uint32 payload length><PCM16LE mono>
        # The generation lets the browser drop late audio from an interrupted turn.
        frame = struct.pack("<II", generation, len(pcm)) + pcm
        async with self._lock:
            await self.websocket.send_bytes(frame)


def create_app(settings: Settings | None = None, models: LocalSpeechModels | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    state: dict = {"models": models, "harness": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
            stream=sys.stdout,
            force=True,
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("faster_whisper").setLevel(logging.WARNING)
        log.info(
            "Starting Mox voice server on %s:%d — local speech, model=%s",
            settings.host,
            settings.port,
            settings.llm_model,
        )
        if state["models"] is None:
            state["models"] = await asyncio.to_thread(LocalSpeechModels, settings)
        app.state.models = state["models"]
        if state["harness"] is None:
            state["harness"] = HarnessRuntime(settings)
        app.state.harness = state["harness"]
        log.info("Mox voice server ready")
        try:
            yield
        finally:
            log.info("Mox voice server shutting down")
            harness: HarnessRuntime | None = state.get("harness")
            if harness is not None:
                if harness.is_busy():
                    harness.cancel_task()
                await harness.stop_stream()

    app = FastAPI(title="Mox Voice Room", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    async def health() -> dict:
        models: LocalSpeechModels | None = getattr(app.state, "models", None)
        instance = hashlib.sha256(settings.token.encode("utf-8")).hexdigest()[:16] if settings.token else ""
        return {
            "ok": models is not None and models.ready,
            "service": "mox-voice-room",
            "instance": instance,
            "assistantName": settings.assistant_name,
            "llmModel": settings.llm_model,
            "sttModel": settings.stt_model,
            "ttsVoices": list(settings.tts_voices),
            "ttsVoice": settings.tts_voice,
            "harness": bool(getattr(app.state, "harness", None)),
            "startupMs": models.startup_ms if models else None,
            "device": models.device_info if models else None,
        }

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        if not await _accept_socket(websocket, settings):
            return
        conn = WSConnection(websocket)
        session = VoiceSession(conn, app.state.models, settings, harness=app.state.harness)
        await session.hello()
        try:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                raw_bytes = message.get("bytes")
                if raw_bytes is not None:
                    try:
                        await session.handle_audio(raw_bytes)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("audio handling failed: %s", type(exc).__name__)
                        await conn.send_json(
                            {"type": "error", "scope": "audio", "message": "Audio processing hiccup.", "detail": str(exc)[:200]}
                        )
                    continue
                raw_text = message.get("text")
                if raw_text is not None:
                    try:
                        data = json.loads(raw_text)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    try:
                        await session.handle_control(data)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("control handling failed for %r", data.get("type"))
                        await conn.send_json(
                            {
                                "type": "error",
                                "scope": "control",
                                "message": "Something went sideways. I'm still here.",
                                "detail": str(exc)[:200],
                            }
                        )
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            log.warning("websocket closed unexpectedly: %s", type(exc).__name__)
        finally:
            await session.close()

    @app.websocket("/ws/harness")
    async def harness_endpoint(websocket: WebSocket) -> None:
        if not await _accept_socket(websocket, settings):
            return
        runtime: HarnessRuntime = app.state.harness
        queue: asyncio.Queue = asyncio.Queue(maxsize=3000)
        runtime.subscribe(queue)
        try:
            await websocket.send_text(json.dumps(runtime.snapshot(), ensure_ascii=False))
        except Exception:  # noqa: BLE001
            runtime.unsubscribe(queue)
            return

        async def sender() -> None:
            while True:
                event = await queue.get()
                await websocket.send_text(json.dumps(event, ensure_ascii=False, separators=(",", ":")))

        async def receiver() -> None:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                raw = message.get("text")
                if raw is None:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    await _handle_harness_message(runtime, data)

        send_task = asyncio.create_task(sender(), name="harness-ws-send")
        receive_task = asyncio.create_task(receiver(), name="harness-ws-receive")
        try:
            done, pending = await asyncio.wait({send_task, receive_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                try:
                    task.result()
                except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError):
                    pass
                except Exception as exc:  # noqa: BLE001
                    log.debug("harness websocket ended: %s", type(exc).__name__)
        finally:
            runtime.unsubscribe(queue)
            for task in (send_task, receive_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(send_task, receive_task, return_exceptions=True)

    # The Electron window loads the UI from this local HTTP origin so microphone,
    # AudioWorklet and WebSocket APIs behave exactly as they do in Chromium.
    app.mount("/app", StaticFiles(directory=str(ROOT / "src"), html=True), name="app")

    return app


async def _handle_harness_message(runtime: HarnessRuntime, data: dict) -> None:
    kind = data.get("type")
    if kind == "harness.submit_task":
        try:
            runtime.submit_task(str(data.get("instruction") or ""), source=str(data.get("source") or "studio"))
        except HarnessError as exc:
            runtime.publish("harness.error", {"message": str(exc), "scope": "task"})
    elif kind == "harness.cancel_task":
        runtime.cancel_task()
    elif kind == "harness.approval":
        runtime.resolve_approval(str(data.get("approvalId") or ""), str(data.get("decision") or "deny"))
    elif kind == "stream.start":
        bounds = data.get("bounds") if isinstance(data.get("bounds"), dict) else None
        asyncio.create_task(_stream_task(runtime.start_stream(bounds)))
    elif kind == "stream.stop":
        await runtime.stop_stream()
    elif kind == "stream.update_bounds":
        bounds = data.get("bounds") if isinstance(data.get("bounds"), dict) else None
        if bounds:
            asyncio.create_task(_stream_task(runtime.update_stream_bounds(bounds)))
    elif kind == "harness.get_state":
        # Re-send the current snapshot to this subscriber. Used after reconnecting.
        runtime.publish("harness.sync", {"state": runtime.snapshot()})
    elif kind == "harness.ping":
        runtime.publish("harness.pong", {"t": data.get("t")})


async def _stream_task(coro) -> None:
    try:
        await coro
    except Exception as exc:  # noqa: BLE001
        log.warning("Twitch stream action failed: %s", type(exc).__name__)


if __name__ == "__main__":
    load_environment()
    cfg = Settings.from_env()
    uvicorn.run(
        create_app(cfg),
        host=cfg.host,
        port=cfg.port,
        log_level="info",
        access_log=False,
        use_colors=False,
    )
