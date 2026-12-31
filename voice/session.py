"""One live voice conversation: VAD, STT, streaming model, TTS and barge-in."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import struct
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from harness.agents import HarnessError

from .config import Settings
from .inference import LocalSpeechModels
from .llm import LLMError, stream_chat
from .text import (
    VOICE_DELEGATE_TOOL,
    SpeechChunker,
    build_system_prompt,
    clean_for_speech,
    fit_history,
    is_control_phrase,
)
from .vad import SpeechEnd, SpeechStart, StreamingVAD

log = logging.getLogger("voice.session")


class Connection(Protocol):
    async def send_json(self, payload: dict) -> None: ...
    async def send_audio(self, generation: int, pcm: bytes) -> None: ...


@dataclass
class ActiveTurn:
    id: int
    generation: int
    user_text: str
    started_at: float
    metrics: dict[str, Any] = field(default_factory=dict)
    text_parts: list[str] = field(default_factory=list)
    run_task: asyncio.Task | None = None
    tts_task: asyncio.Task | None = None
    cancelled: bool = False
    history_recorded: bool = False
    serve_done: bool = False
    playback_ended: bool = False
    audio_sent: bool = False
    tts_failed: bool = False


@dataclass
class Announcement:
    generation: int
    turn_id: str
    text: str
    audio_sent: bool = False
    final_sent: bool = False
    cancelled: bool = False
    history_recorded: bool = False
    playback_done: asyncio.Event = field(default_factory=asyncio.Event)


def _limit_speech(text: str, limit: int = 280) -> str:
    clean = " ".join(clean_for_speech(str(text or "")).split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    boundary = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("; "))
    if boundary > int(limit * 0.55):
        return cut[: boundary + 1].strip()
    return cut.rsplit(" ", 1)[0].strip() + "…"


class VoiceSession:
    def __init__(
        self,
        conn: Connection,
        models: LocalSpeechModels,
        settings: Settings,
        harness: Any | None = None,
    ) -> None:
        self.conn = conn
        self.models = models
        self.settings = settings
        self.harness = harness
        self.assistant_name = settings.assistant_name
        self.engaged = False
        self.state = "idle"
        self.history: list[dict] = []
        self.vad = StreamingVAD(
            threshold=settings.vad_threshold,
            barge_threshold=settings.vad_barge_threshold,
            start_frames=settings.vad_start_frames,
            endpoint_silence_ms=settings.endpoint_silence_ms,
            sample_rate=settings.input_sample_rate,
            frame_samples=settings.frame_samples,
        )
        self.current_voice = settings.tts_voice
        self.current_speed = settings.tts_speed
        self.active_turn: ActiveTurn | None = None
        self._turn_seq = 0
        self._generation_seq = 0
        self._user_epoch = 0
        self.in_user_speech = False
        self._partial_task: asyncio.Task | None = None
        self._finalize_tasks: set[asyncio.Task] = set()
        self._last_partial_text = ""
        self._turn_metrics_seq = 0
        self._closed = False
        self._announcement: Announcement | None = None
        self._announce_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=32)
        self._last_narration_text = ""
        self._last_narration_at = 0.0
        self._announce_loop_task: asyncio.Task | None = None
        self._harness_queue: asyncio.Queue | None = None
        self._harness_listener_task: asyncio.Task | None = None
        self._last_harness_task_status: str | None = None
        if harness is not None:
            self._harness_queue = asyncio.Queue(maxsize=4000)
            harness.subscribe(self._harness_queue)
            self._announce_loop_task = asyncio.create_task(self._announcement_loop(), name="voice-announcer")
            self._harness_listener_task = asyncio.create_task(self._harness_listener(), name="voice-harness-listener")

    # ------------------------------------------------------------------ events
    async def _emit(self, payload: dict) -> None:
        try:
            await self.conn.send_json(payload)
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                log.debug("send failed (%s)", type(exc).__name__)

    async def _state(self, state: str, detail: str = "") -> None:
        if self.state == state and not detail:
            return
        self.state = state
        await self._emit(
            {
                "type": "state",
                "state": state,
                "detail": detail,
                "engaged": self.engaged,
                "generation": self.active_turn.generation if self.active_turn else None,
            }
        )

    async def hello(self) -> None:
        await self._emit(
            {
                "type": "session.hello",
                "assistantName": self.assistant_name,
                "config": self.settings.public_config(),
                "startupMs": self.models.startup_ms,
                "device": self.models.device_info,
                "state": self.state,
            }
        )

    # ------------------------------------------------------------- main input
    async def handle_control(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "hello":
            await self.hello()
        elif kind == "listen.start":
            await self._start_listening(message)
        elif kind == "listen.stop":
            await self._stop_listening("user")
        elif kind == "interrupt":
            await self._manual_interrupt()
        elif kind == "text":
            await self._submit_text(str(message.get("text", "")))
        elif kind == "settings":
            await self._apply_settings(message)
        elif kind == "reset":
            await self._reset_conversation()
        elif kind == "playback.started":
            self._on_playback_started(message)
        elif kind == "playback.ended":
            await self._on_playback_ended(message)
        elif kind == "ping":
            await self._emit({"type": "pong", "t": time.time()})
        else:
            log.debug("ignoring unknown client message type=%r", kind)

    async def handle_audio(self, payload: bytes) -> None:
        """Consume framed PCM16 from the browser. Never block on model work here."""
        if not self.engaged or self._closed:
            return
        frame_bytes = self.settings.frame_samples * 2
        for offset in range(0, len(payload) - frame_bytes + 1, frame_bytes):
            raw = payload[offset : offset + frame_bytes]
            frame = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            try:
                events = self.vad.accept(
                    frame,
                    assistant_active=(
                        (self.active_turn is not None and not self.active_turn.cancelled)
                        or self._announcement is not None
                    ),
                )
            except Exception:  # noqa: BLE001
                log.exception("VAD frame failed")
                continue
            for event in events:
                if isinstance(event, SpeechStart):
                    await self._on_speech_start(event)
                elif isinstance(event, SpeechEnd):
                    self._on_speech_end(event)

    # ------------------------------------------------------------- VAD events
    async def _on_speech_start(self, event: SpeechStart) -> None:
        self._user_epoch += 1
        epoch = self._user_epoch
        self.in_user_speech = True
        self._last_partial_text = ""
        log.info("speech start epoch=%d p=%.2f", epoch, event.probability)
        if self.active_turn is not None:
            await self._interrupt_active("barge_in")
        if self._announcement is not None:
            await self._interrupt_announcement("barge_in")
        await self._emit({"type": "voice.speech_start", "utteranceId": epoch})
        await self._state("listening", "I hear you.")
        self._cancel_partial_task()
        if self.settings.use_partial_stt and self.models.partial_stt is not None:
            self._partial_task = asyncio.create_task(self._partial_loop(epoch))

    def _on_speech_end(self, event: SpeechEnd) -> None:
        epoch = self._user_epoch
        self.in_user_speech = False
        self._cancel_partial_task()
        log.info(
            "speech end epoch=%d audio=%.2fs voiced=%.2fs",
            epoch,
            event.duration_ms / 1000,
            event.voiced_ms / 1000,
        )
        task = asyncio.create_task(self._finalize_utterance(epoch, event))
        self._finalize_tasks.add(task)
        task.add_done_callback(self._finalize_tasks.discard)

    def _cancel_partial_task(self) -> None:
        if self._partial_task is not None and not self._partial_task.done():
            self._partial_task.cancel()
        self._partial_task = None

    async def _partial_loop(self, epoch: int) -> None:
        interval = self.settings.partial_interval_ms / 1000.0
        next_at = time.perf_counter() + interval
        try:
            while (
                epoch == self._user_epoch
                and self.in_user_speech
                and self.engaged
                and not self._closed
            ):
                delay = next_at - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                next_at += interval
                audio = self.vad.snapshot_audio()
                if audio.size < int(self.settings.input_sample_rate * 0.40):
                    continue
                text = await asyncio.to_thread(self.models.transcribe, audio, True)
                if (
                    epoch != self._user_epoch
                    or not self.in_user_speech
                    or not self.engaged
                    or self._closed
                ):
                    break
                text = text.strip()
                if text and text != self._last_partial_text:
                    self._last_partial_text = text
                    await self._emit({"type": "transcript.delta", "role": "user", "text": text, "utteranceId": epoch})
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("partial transcription failed")

    async def _finalize_utterance(self, epoch: int, event: SpeechEnd) -> None:
        t0 = time.perf_counter()
        try:
            text = await asyncio.to_thread(self.models.transcribe, event.audio, False)
        except Exception:  # noqa: BLE001
            log.exception("final transcription failed")
            await self._emit({"type": "error", "message": "I couldn't transcribe that. Try again in a second."})
            await self._state("listening")
            return
        stt_ms = round((time.perf_counter() - t0) * 1000, 1)
        if epoch != self._user_epoch or not self.engaged or self._closed:
            log.info("discarding stale utterance epoch=%d", epoch)
            return
        text = text.strip()
        await self._emit(
            {
                "type": "transcript.final",
                "role": "user",
                "text": text,
                "utteranceId": epoch,
                "sttMs": stt_ms,
            }
        )
        if not text:
            await self._state("listening")
            return
        control = is_control_phrase(text)
        if control == "sleep":
            await self._stop_listening("voice_command")
            return
        if control == "reset":
            await self._reset_conversation()
            return
        if control == "interrupt":
            await self._state("listening")
            return
        if self.active_turn is not None:
            # Normally the turn was cancelled at speech start; this is a safety net.
            await self._interrupt_active("new_utterance")
        await self._start_response(
            text,
            {
                "endpoint_silence_ms": self.settings.endpoint_silence_ms,
                "stt_ms": stt_ms,
                "utterance_ms": event.duration_ms,
            },
        )

    async def _submit_text(self, raw: str) -> None:
        text = " ".join(raw.split()).strip()
        if not text:
            return
        # A typed message invalidates any sentence still being finalized from the mic.
        self._user_epoch += 1
        self.in_user_speech = False
        self._cancel_partial_task()
        self.vad.reset()
        if self.active_turn is not None:
            await self._interrupt_active("typed_interrupt")
        if self._announcement is not None:
            await self._interrupt_announcement("typed_interrupt")
        await self._emit({"type": "transcript.final", "role": "user", "text": text, "source": "typed"})
        await self._start_response(text, {"source": "typed"})

    # ----------------------------------------------------------- turn lifecycle
    async def _start_response(self, user_text: str, base_metrics: dict) -> None:
        self._turn_seq += 1
        self._generation_seq += 1
        turn = ActiveTurn(
            id=self._turn_seq,
            generation=self._generation_seq,
            user_text=user_text,
            started_at=time.perf_counter(),
            metrics={"turn": self._turn_seq, **base_metrics},
        )
        self.active_turn = turn
        self.history.append({"role": "user", "content": user_text})
        await self._state("thinking", "Thinking…")
        turn.run_task = asyncio.create_task(self._run_turn(turn), name=f"turn-{turn.id}")
        turn.run_task.add_done_callback(lambda task, t=turn: self._turn_task_done(t, task))

    def _turn_task_done(self, turn: ActiveTurn, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("turn %d task failed", turn.id, exc_info=exc)
            if self.active_turn is turn:
                self.active_turn = None
                asyncio.create_task(self._state("listening" if self.engaged else "idle"))

    def _llm_messages(self) -> list[dict]:
        history = fit_history(
            self.history,
            self.settings.history_messages,
            self.settings.history_char_budget,
        )
        return [
            {"role": "system", "content": build_system_prompt(self.assistant_name, has_hands=self.harness is not None)},
            *history,
        ]

    def _voice_tools(self) -> list[dict]:
        return [VOICE_DELEGATE_TOOL] if self.harness is not None else []

    async def _run_turn(self, turn: ActiveTurn) -> None:
        queue: asyncio.Queue[str | None] = asyncio.Queue()
        turn.tts_task = asyncio.create_task(self._tts_worker(turn, queue), name=f"tts-{turn.id}")
        chunker = SpeechChunker()
        llm_failure: str | None = None
        try:
            try:
                async for delta in stream_chat(
                    self.settings,
                    self._llm_messages(),
                    turn.metrics,
                    tools=self._voice_tools(),
                ):
                    if turn.cancelled or self.active_turn is not turn:
                        return
                    turn.text_parts.append(delta)
                    await self._emit(
                        {
                            "type": "assistant.delta",
                            "role": "assistant",
                            "turnId": turn.id,
                            "generation": turn.generation,
                            "text": delta,
                        }
                    )
                    for phrase in chunker.feed(delta):
                        await queue.put(phrase)
            except asyncio.CancelledError:
                raise
            except (LLMError, Exception) as exc:  # noqa: BLE001
                llm_failure = str(exc)
                log.error("local model failed: %s", str(exc)[:500])
                await self._emit(
                    {
                        "type": "error",
                        "scope": "llm",
                        "message": "My local brain didn't answer. Give me a moment and try again.",
                        "detail": str(exc)[:300],
                    }
                )
            if turn.cancelled:
                return
            if llm_failure is not None and not "".join(turn.text_parts).strip():
                apology = "My local brain just glitched. Give me a second, then try that again?"
                turn.text_parts.append(apology)
                await self._emit(
                    {
                        "type": "assistant.delta",
                        "role": "assistant",
                        "turnId": turn.id,
                        "generation": turn.generation,
                        "text": apology,
                    }
                )
                await queue.put(apology)
            if turn.cancelled:
                return

            # The presence model can hand real project work to the native harness.
            delegated = False
            for call in turn.metrics.get("tool_calls") or []:
                if call.get("name") != "delegate_coding_task":
                    continue
                args = call.get("arguments") or {}
                if not isinstance(args, dict):
                    args = {}
                instruction = str(args.get("instruction") or "").strip()
                problem = ""
                if self.harness is None:
                    problem = "My coding team isn't connected right now. Give it a second and ask again?"
                elif not instruction:
                    parse_error = str(args.get("__parse_error__") or "")
                    log.warning(
                        "delegate_coding_task had no usable instruction (finish_reason=%s, parse_error=%s)",
                        turn.metrics.get("finish_reason"),
                        parse_error[:160] or "none",
                    )
                    problem = (
                        "I lost the task details while writing them down. Say it once more?"
                        if parse_error
                        else "I didn't catch enough of the job to hand it over. Tell me again?"
                    )
                else:
                    try:
                        task = self.harness.submit_task(instruction, source="voice")
                        delegated = True
                        log.info("voice delegated to harness task=%s", task.id)
                        await self._emit({"type": "voice.delegated", "taskId": task.id})
                    except HarnessError as exc:
                        problem = f"I couldn't start that job: {str(exc)[:140]}"
                    except Exception as exc:  # noqa: BLE001
                        log.exception("delegation failed")
                        problem = f"I couldn't start that job: {str(exc)[:140]}"
                if problem:
                    turn.text_parts.append(problem)
                    await self._emit(
                        {
                            "type": "assistant.delta",
                            "role": "assistant",
                            "turnId": turn.id,
                            "generation": turn.generation,
                            "text": problem,
                        }
                    )
                    await queue.put(problem)
                break
            if delegated and not "".join(turn.text_parts).strip():
                ack = "On it. I'll take a look."
                turn.text_parts.append(ack)
                await self._emit(
                    {
                        "type": "assistant.delta",
                        "role": "assistant",
                        "turnId": turn.id,
                        "generation": turn.generation,
                        "text": ack,
                    }
                )
                await queue.put(ack)
            for phrase in chunker.flush():
                await queue.put(phrase)
            await queue.put(None)
            if turn.tts_task is not None:
                await asyncio.gather(turn.tts_task, return_exceptions=True)
            if turn.cancelled:
                return
            text = "".join(turn.text_parts).strip()
            self._record_assistant(turn, interrupted=False)
            turn.serve_done = True
            metrics = self._final_metrics(turn)
            await self._emit(
                {
                    "type": "assistant.final",
                    "role": "assistant",
                    "turnId": turn.id,
                    "generation": turn.generation,
                    "text": text,
                    "interrupted": False,
                    "metrics": metrics,
                }
            )
            if turn.playback_ended or not turn.audio_sent:
                await self._finish_playback(turn)
        except asyncio.CancelledError:
            raise
        finally:
            if turn.cancelled and turn.tts_task is not None and not turn.tts_task.done():
                turn.tts_task.cancel()

    def _record_assistant(self, turn: ActiveTurn, interrupted: bool) -> None:
        if turn.history_recorded:
            return
        text = "".join(turn.text_parts).strip()
        turn.history_recorded = True
        if text:
            # No meta note here: the model can naturally recover from an interrupted
            # thought from the partial content itself.
            self.history.append({"role": "assistant", "content": text})

    def _final_metrics(self, turn: ActiveTurn) -> dict:
        m = dict(turn.metrics)
        m["first_audio_ms"] = round((time.perf_counter() - turn.started_at) * 1000, 1) if not turn.audio_sent else m.get("first_audio_ms")
        m["interrupted"] = turn.cancelled
        if "ttft_ms" in m:
            m["llm_ttft_ms"] = m.pop("ttft_ms")
        if "llm_total_ms" in m:
            m["llm_total_ms"] = round(float(m["llm_total_ms"]), 1)
        return m

    async def _tts_worker(self, turn: ActiveTurn, queue: asyncio.Queue[str | None]) -> None:
        first_audio = True
        try:
            while True:
                phrase = await queue.get()
                if phrase is None:
                    break
                if turn.cancelled:
                    break
                started = time.perf_counter()
                pieces = await asyncio.to_thread(
                    self.models.synthesize,
                    phrase,
                    self.current_voice,
                    self.current_speed,
                )
                if turn.cancelled:
                    break
                if "tts_first_ms" not in turn.metrics:
                    turn.metrics["tts_first_ms"] = round((time.perf_counter() - started) * 1000, 1)
                if pieces and first_audio:
                    await self._emit(
                        {
                            "type": "speech.begin",
                            "generation": turn.generation,
                            "turnId": turn.id,
                            "sampleRate": pieces[0].sample_rate,
                            "voice": self.current_voice,
                        }
                    )
                    first_audio = False
                for piece in pieces:
                    if turn.cancelled:
                        break
                    await self.conn.send_audio(turn.generation, piece.pcm)
                    turn.metrics["tts_audio_ms"] = turn.metrics.get("tts_audio_ms", 0) + piece.duration_ms
                    if not turn.audio_sent:
                        turn.audio_sent = True
                        turn.metrics["first_audio_ms"] = round((time.perf_counter() - turn.started_at) * 1000, 1)
                        await self._state("speaking", "Speaking…")
            if not turn.cancelled and turn.audio_sent:
                await self._emit(
                    {
                        "type": "speech.end",
                        "generation": turn.generation,
                        "turnId": turn.id,
                        "audioMs": turn.metrics.get("tts_audio_ms", 0),
                    }
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            turn.tts_failed = True
            log.exception("TTS failed")
            await self._emit(
                {
                    "type": "error",
                    "scope": "tts",
                    "message": "My voice module hit a snag. You can read my reply on screen.",
                    "detail": str(exc)[:300],
                }
            )

    async def _finish_playback(self, turn: ActiveTurn) -> None:
        if self.active_turn is not turn:
            return
        self.active_turn = None
        await self._emit({"type": "turn.metrics", "turnId": turn.id, "metrics": self._final_metrics(turn)})
        await self._state("listening" if self.engaged else "idle", "Ready." if self.engaged else "Asleep.")

    async def _interrupt_active(self, reason: str) -> None:
        turn = self.active_turn
        if turn is None:
            return
        turn.cancelled = True
        self.active_turn = None
        if turn.run_task is not None and not turn.run_task.done():
            turn.run_task.cancel()
        if turn.tts_task is not None and not turn.tts_task.done():
            turn.tts_task.cancel()
        await self._emit(
            {
                "type": "speech.cancel",
                "generation": turn.generation,
                "turnId": turn.id,
                "reason": reason,
            }
        )
        was_speaking = turn.audio_sent
        self._record_assistant(turn, interrupted=True)
        text = "".join(turn.text_parts).strip()
        if text:
            await self._emit(
                {
                    "type": "assistant.final",
                    "role": "assistant",
                    "turnId": turn.id,
                    "generation": turn.generation,
                    "text": text,
                    "interrupted": True,
                    "metrics": self._final_metrics(turn),
                }
            )
        turn.serve_done = True
        log.info("cancelled turn=%d reason=%s after_text=%d speaking=%s", turn.id, reason, len(text), was_speaking)

    # ---------------------------------------------------- harness narration
    async def _harness_listener(self) -> None:
        """Turn the handful of harness events worth saying out loud into speech."""
        queue = self._harness_queue
        if queue is None:
            return
        try:
            while not self._closed:
                event = await queue.get()
                try:
                    await self._handle_harness_event(event)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("harness narration listener failed")
        except asyncio.CancelledError:
            pass

    async def _handle_harness_event(self, event: dict) -> None:
        typ = event.get("type")
        if typ == "harness.activity":
            a = event.get("activity") or {}
            actor = a.get("actor")
            kind = a.get("kind")
            title = str(a.get("title") or "")
            detail = str(a.get("detail") or "")
            if kind == "plan" and actor == "foreman":
                self._enqueue_announcement("Here's my plan. " + _limit_speech(detail, 230))
            elif kind == "result" and actor in {"implementer", "reviewer"} and "run_command" in title and a.get("tone") == "error":
                self._enqueue_announcement("That command failed. " + _limit_speech(detail, 170))
        elif typ == "harness.approval.requested":
            a = event.get("approval") or {}
            combined = " ".join(str(a.get(k) or "") for k in ("title", "reason", "detail"))
            self._enqueue_announcement("I need your okay in the Studio. " + _limit_speech(combined, 210))
        elif typ == "harness.task":
            task = event.get("task") or {}
            status = task.get("status")
            previous = self._last_harness_task_status
            self._last_harness_task_status = status
            if status == "completed" and previous != "completed":
                parts = ["Task complete."]
                if task.get("verdict") == "PASS":
                    parts.append("Review says PASS.")
                elif task.get("verdict"):
                    parts.append(f"Review still says {task['verdict']}.")
                if task.get("result"):
                    parts.append(_limit_speech(str(task["result"]), 250))
                self._enqueue_announcement(" ".join(parts))
            elif status == "remediating" and previous != "remediating":
                verdict = task.get("verdict") or "changes are needed"
                round_no = task.get("reviewRound") or "?"
                max_rounds = task.get("maxReviewRounds") or "?"
                self._enqueue_announcement(
                    f"The reviewer says {verdict}. The Implementer is fixing the findings. "
                    f"Revision {round_no} of {max_rounds}."
                )
            elif status == "needs_attention" and previous != "needs_attention":
                verdict = task.get("verdict")
                if verdict:
                    opening = f"Task finished, but the review still says {verdict}."
                else:
                    opening = "Task finished, but the review could not complete."
                result = _limit_speech(str(task.get("result") or "Check the Studio for details."), 250)
                self._enqueue_announcement(f"{opening} {result}")
            elif status == "failed" and previous != "failed":
                self._enqueue_announcement(
                    "That task ran into a problem. " + _limit_speech(str(task.get("error") or "Check the Studio for details."), 180)
                )
            elif status == "cancelled" and previous != "cancelled":
                self._enqueue_announcement("I've stopped that task.")
        elif typ == "harness.restart.requested":
            self._enqueue_announcement("Update applied. Restarting now to load my new code.")

    def _enqueue_announcement(self, text: str) -> None:
        if self._closed:
            return
        cleaned = " ".join(clean_for_speech(str(text or "")).split())
        if not cleaned:
            return
        cleaned = _limit_speech(cleaned, 420)
        now = time.monotonic()
        if cleaned == self._last_narration_text and now - self._last_narration_at < 9.0:
            return
        self._last_narration_text = cleaned
        self._last_narration_at = now
        try:
            self._announce_queue.put_nowait(cleaned)
        except asyncio.QueueFull:
            try:
                self._announce_queue.get_nowait()
                self._announce_queue.put_nowait(cleaned)
            except Exception:  # noqa: BLE001
                pass
        log.info("queued voice update chars=%d", len(cleaned))

    async def _announcement_loop(self) -> None:
        try:
            while not self._closed:
                text = await self._announce_queue.get()
                try:
                    while not self._closed and (
                        self.active_turn is not None or self.in_user_speech or self._announcement is not None
                    ):
                        await asyncio.sleep(0.12)
                    if self._closed:
                        return
                    await self._speak_announcement(text)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("announcement failed")
                    ann = self._announcement
                    if ann is not None and self._announcement is ann:
                        self._announcement = None
                    await self._state("listening" if self.engaged else "idle", "Ready." if self.engaged else "Asleep.")
        except asyncio.CancelledError:
            pass

    def _record_announcement_history(self, ann: Announcement) -> None:
        if ann.history_recorded:
            return
        ann.history_recorded = True
        if ann.text:
            self.history.append({"role": "assistant", "content": ann.text})

    async def _speak_announcement(self, text: str) -> None:
        if self._closed or self._announcement is not None:
            return
        self._generation_seq += 1
        gen = self._generation_seq
        turn_id = f"ann-{gen}"
        ann = Announcement(generation=gen, turn_id=turn_id, text=text)
        self._announcement = ann
        try:
            await self._emit(
                {
                    "type": "assistant.delta",
                    "role": "assistant",
                    "turnId": turn_id,
                    "generation": gen,
                    "text": text,
                }
            )
            await self._state("speaking", "Task update")
            chunker = SpeechChunker(max_chars=220)
            phrases = chunker.feed(text) + chunker.flush()
            first_audio = False
            audio_ms = 0
            for phrase in phrases:
                if ann.cancelled or self._closed:
                    break
                pieces = await asyncio.to_thread(self.models.synthesize, phrase, self.current_voice, self.current_speed)
                if ann.cancelled or self._closed:
                    break
                if pieces and not first_audio:
                    await self._emit(
                        {
                            "type": "speech.begin",
                            "generation": gen,
                            "turnId": turn_id,
                            "sampleRate": pieces[0].sample_rate,
                            "voice": self.current_voice,
                        }
                    )
                    first_audio = True
                for piece in pieces:
                    if ann.cancelled or self._closed:
                        break
                    await self.conn.send_audio(gen, piece.pcm)
                    ann.audio_sent = True
                    audio_ms += piece.duration_ms
            if not ann.cancelled and not self._closed and ann.audio_sent:
                await self._emit(
                    {
                        "type": "speech.end",
                        "generation": gen,
                        "turnId": turn_id,
                        "audioMs": audio_ms,
                        "announcement": True,
                    }
                )
                ann.final_sent = True
                await self._emit(
                    {
                        "type": "assistant.final",
                        "role": "assistant",
                        "turnId": turn_id,
                        "generation": gen,
                        "text": text,
                        "interrupted": False,
                        "metrics": None,
                    }
                )
                self._record_announcement_history(ann)
                try:
                    await asyncio.wait_for(ann.playback_done.wait(), timeout=30.0)
                except asyncio.TimeoutError:
                    log.warning("voice update playback ack timed out generation=%d", gen)
            elif not ann.cancelled and not self._closed and not ann.audio_sent:
                ann.final_sent = True
                await self._emit(
                    {
                        "type": "assistant.final",
                        "role": "assistant",
                        "turnId": turn_id,
                        "generation": gen,
                        "text": text,
                        "interrupted": True,
                        "metrics": None,
                    }
                )
                self._record_announcement_history(ann)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("voice update synthesis failed")
            await self._emit(
                {
                    "type": "error",
                    "scope": "tts",
                    "message": "A task update couldn't be spoken aloud; the details are in the Studio.",
                    "detail": str(exc)[:300],
                }
            )
        finally:
            if self._announcement is ann and not ann.cancelled:
                await self._finish_announcement(ann)

    async def _finish_announcement(self, ann: Announcement) -> None:
        if self._announcement is ann:
            self._announcement = None
        if not self._closed:
            await self._state("listening" if self.engaged else "idle", "Ready." if self.engaged else "Asleep.")

    async def _interrupt_announcement(self, reason: str) -> None:
        ann = self._announcement
        if ann is None:
            return
        ann.cancelled = True
        self._announcement = None
        ann.playback_done.set()
        await self._emit(
            {
                "type": "speech.cancel",
                "generation": ann.generation,
                "turnId": ann.turn_id,
                "reason": reason,
            }
        )
        if not ann.final_sent:
            await self._emit(
                {
                    "type": "assistant.final",
                    "role": "assistant",
                    "turnId": ann.turn_id,
                    "generation": ann.generation,
                    "text": ann.text,
                    "interrupted": True,
                    "metrics": None,
                }
            )
            self._record_announcement_history(ann)
        log.info("cancelled voice update generation=%d reason=%s", ann.generation, reason)

    # ------------------------------------------------------------ client acks
    def _on_playback_started(self, message: dict) -> None:
        turn = self.active_turn
        if turn is not None and message.get("generation") == turn.generation:
            turn.metrics["client_playback_started_ms"] = message.get("sinceFirstAudioMs")

    async def _on_playback_ended(self, message: dict) -> None:
        ann = self._announcement
        if ann is not None and message.get("generation") == ann.generation:
            ann.playback_done.set()
            return
        turn = self.active_turn
        if turn is None or message.get("generation") != turn.generation:
            return
        turn.playback_ended = True
        if turn.serve_done:
            await self._finish_playback(turn)

    async def _manual_interrupt(self) -> None:
        had_announcement = self._announcement is not None
        if self.active_turn is not None:
            await self._interrupt_active("manual")
        if self._announcement is not None:
            await self._interrupt_announcement("manual")
        if self.engaged:
            self.in_user_speech = False
            self._cancel_partial_task()
            self.vad.reset()
            await self._state("listening", "Ready.")
        elif had_announcement:
            await self._state("idle", "Asleep.")

    # ---------------------------------------------------------- session control
    async def _apply_settings(self, message: dict) -> None:
        voice = message.get("voice")
        speed = message.get("speed")
        if isinstance(voice, str) and voice in self.settings.tts_voices:
            self.current_voice = voice
        if isinstance(speed, (int, float)) and 0.75 <= float(speed) <= 1.3:
            self.current_speed = float(speed)
        await self._emit(
            {
                "type": "settings.applied",
                "voice": self.current_voice,
                "voices": list(self.settings.tts_voices),
                "speed": self.current_speed,
            }
        )

    async def _start_listening(self, message: dict) -> None:
        voice = message.get("voice")
        speed = message.get("speed")
        if isinstance(voice, str) and voice in self.settings.tts_voices:
            self.current_voice = voice
        if isinstance(speed, (int, float)) and 0.75 <= float(speed) <= 1.3:
            self.current_speed = float(speed)
        self.engaged = True
        self._user_epoch += 1
        self.in_user_speech = False
        self._cancel_partial_task()
        self.vad.reset()
        if self.active_turn is None and self._announcement is None:
            await self._state("listening", "Listening…")

    async def _stop_listening(self, reason: str) -> None:
        self.engaged = False
        self._user_epoch += 1
        self.in_user_speech = False
        self._cancel_partial_task()
        self.vad.reset()
        if self.active_turn is not None:
            await self._interrupt_active(reason)
        if self._announcement is not None:
            await self._interrupt_announcement(reason)
        await self._state("idle", "Asleep.")

    async def _reset_conversation(self) -> None:
        if self.active_turn is not None:
            await self._interrupt_active("reset")
        if self._announcement is not None:
            await self._interrupt_announcement("reset")
        self.history.clear()
        self._user_epoch += 1
        self.in_user_speech = False
        self._cancel_partial_task()
        self.vad.reset()
        await self._emit({"type": "history.cleared"})
        await self._state("listening" if self.engaged else "idle", "Fresh start.")

    async def close(self) -> None:
        self._closed = True
        self.engaged = False
        self._user_epoch += 1
        self._cancel_partial_task()
        for task in list(self._finalize_tasks):
            task.cancel()
        if self.active_turn is not None:
            turn = self.active_turn
            turn.cancelled = True
            self.active_turn = None
            if turn.run_task is not None and not turn.run_task.done():
                turn.run_task.cancel()
            if turn.tts_task is not None and not turn.tts_task.done():
                turn.tts_task.cancel()
        ann = self._announcement
        if ann is not None:
            ann.cancelled = True
            ann.playback_done.set()
            self._announcement = None
        for task in (self._announce_loop_task, self._harness_listener_task):
            if task is not None and not task.done():
                task.cancel()
        if self.harness is not None and self._harness_queue is not None:
            try:
                self.harness.unsubscribe(self._harness_queue)
            except Exception:  # noqa: BLE001
                pass
