import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

import voice.session as session_module
from harness.agents import HarnessError
from voice.config import Settings
from voice.inference import TtsPiece
from voice.session import VoiceSession
from voice.vad import SpeechEnd, SpeechStart


class FakeConnection:
    def __init__(self):
        self.events = []
        self.audio = []

    async def send_json(self, payload):
        self.events.append(payload)

    async def send_audio(self, generation, pcm):
        self.audio.append((generation, pcm))

    def types(self):
        return [e["type"] for e in self.events]


class FakeModels:
    partial_stt = None
    startup_ms = {}
    device_info = {}

    def __init__(self):
        self.transcript = "Hello Mox, how are you?"
        self.synth_calls = []

    def transcribe(self, audio, partial=False):
        return self.transcript

    def synthesize(self, text, voice, speed):
        self.synth_calls.append((text, voice, speed))
        # 50 ms of silence in 24 kHz PCM16
        return [TtsPiece(pcm=b"\x00\x00" * 1200, sample_rate=24000, duration_ms=50, text=text)]


async def wait_for(predicate, timeout=1.5):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.005)
    return False


@pytest.fixture
def patched_llm(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, **kwargs):
        metrics = metrics if metrics is not None else {}
        metrics["ttft_ms"] = 12.5
        for part in ("Nice, ", "I'm here. ", "What are we building?"):
            await asyncio.sleep(0.002)
            yield part
        metrics["llm_total_ms"] = 25.0

    monkeypatch.setattr(session_module, "stream_chat", fake_stream)


def make_session(monkeypatch):
    settings = replace(
        Settings.from_env(),
        use_partial_stt=False,
        tts_warmup=False,
        token="",
        endpoint_silence_ms=96,
    )
    conn = FakeConnection()
    models = FakeModels()
    session = VoiceSession(conn, models, settings)
    return session, conn, models


@pytest.mark.asyncio
async def test_full_turn_audio_and_playback_roundtrip(monkeypatch, patched_llm):
    session, conn, models = make_session(monkeypatch)
    await session.handle_control({"type": "listen.start"})
    assert session.engaged and conn.events[-1]["state"] == "listening"

    await session._on_speech_start(SpeechStart(probability=0.9, frame_index=1))
    session._on_speech_end(SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1))
    assert await wait_for(lambda: "assistant.final" in conn.types())

    types = conn.types()
    assert "assistant.delta" in types
    assert "speech.begin" in types and "speech.end" in types
    assert "assistant.final" in types
    assert conn.audio and conn.audio[0][0] == session._generation_seq
    assert types.index("speech.begin") < types.index("speech.end") < types.index("assistant.final")
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert final["text"].endswith("What are we building?")
    assert final["interrupted"] is False
    assert "first_audio_ms" in final["metrics"]

    # Simulate the browser finishing playback.
    await session.handle_control({"type": "playback.ended", "generation": final["generation"]})
    assert await wait_for(lambda: "turn.metrics" in conn.types())
    assert conn.types().index("speech.end") < conn.types().index("turn.metrics")
    assert session.active_turn is None
    assert conn.events[-1]["state"] == "listening"
    assert session.history[-1]["role"] == "assistant"
    await session.close()


@pytest.mark.asyncio
async def test_barge_in_cancels_and_truncated_reply_stays_in_history(monkeypatch, patched_llm):
    session, conn, models = make_session(monkeypatch)
    await session.handle_control({"type": "listen.start"})
    session._on_speech_end(
        SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1)
    )
    assert await wait_for(lambda: "speech.begin" in conn.types())
    assert session.active_turn is not None
    # First speech end already started a response because epoch 0 matches; no SpeechStart was needed.
    await session._on_speech_start(SpeechStart(probability=0.8, frame_index=32))
    assert session.active_turn is None
    cancel = next(e for e in conn.events if e["type"] == "speech.cancel")
    assert cancel["reason"] == "barge_in"
    final = [e for e in conn.events if e["type"] == "assistant.final"][-1]
    assert final["interrupted"] is True
    assert session.history[-1]["role"] == "assistant"
    assert conn.events[-1]["state"] == "listening"
    await session.close()


@pytest.mark.asyncio
async def test_voice_control_commands_do_not_reach_model(monkeypatch, patched_llm):
    session, conn, models = make_session(monkeypatch)
    models.transcript = "Go to sleep."
    await session.handle_control({"type": "listen.start"})
    session._on_speech_end(
        SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1)
    )
    assert await wait_for(lambda: conn.events[-1]["type"] == "state" and conn.events[-1]["state"] == "idle")
    assert not session.engaged
    assert not session.history
    assert "assistant.delta" not in conn.types()
    await session.close()


class FakeHarness:
    def __init__(self):
        self.queue = None
        self.submitted = []
        self.unsubscribed = False
        self.busy = False

    def subscribe(self, queue):
        self.queue = queue

    def unsubscribe(self, queue):
        self.unsubscribed = True

    def submit_task(self, instruction, source="studio"):
        if self.busy:
            raise HarnessError("already busy")
        self.busy = True
        self.submitted.append((instruction, source))
        return SimpleNamespace(id="task-001")


def make_harness_session(monkeypatch, harness, fake_stream):
    monkeypatch.setattr(session_module, "stream_chat", fake_stream)
    settings = replace(
        Settings.from_env(),
        use_partial_stt=False,
        tts_warmup=False,
        token="",
        endpoint_silence_ms=96,
    )
    conn = FakeConnection()
    models = FakeModels()
    session = VoiceSession(conn, models, settings, harness=harness)
    return session, conn, models, harness


@pytest.mark.asyncio
async def test_voice_tool_delegates_task_and_speaks_ack(monkeypatch):
    seen_tools = []

    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        seen_tools.append(tools)
        metrics["ttft_ms"] = 9.0
        metrics["tool_calls"] = [
            {"id": "call_del", "name": "delegate_coding_task", "arguments": {"instruction": "Add a farewell function to greeter.py."}}
        ]
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    session._on_speech_end(SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1))
    assert await wait_for(lambda: "assistant.final" in conn.types())
    assert seen_tools and seen_tools[0][0]["function"]["name"] == "delegate_coding_task"
    assert harness.submitted == [("Add a farewell function to greeter.py.", "voice")]
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert "On it" in final["text"]
    assert conn.audio, "the acknowledgment should be spoken"
    await session.handle_control({"type": "playback.ended", "generation": final["generation"]})
    assert await wait_for(lambda: "turn.metrics" in conn.types())
    await session.close()
    assert harness.unsubscribed


@pytest.mark.asyncio
async def test_voice_delegation_when_harness_busy_speaks_error_instead(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        metrics["tool_calls"] = [
            {"id": "call_del", "name": "delegate_coding_task", "arguments": {"instruction": "Do a thing."}}
        ]
        if False:
            yield ""

    harness = FakeHarness()
    harness.busy = True
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    session._on_speech_end(SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1))
    assert await wait_for(lambda: "assistant.final" in conn.types())
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert "couldn't start that job" in final["text"]
    assert harness.submitted == []
    await session.close()


@pytest.mark.asyncio
async def test_truncated_delegation_is_explained_plainly_instead_of_silently_lost(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        metrics["finish_reason"] = "length"
        metrics["tool_calls"] = [
            {
                "id": "call_del",
                "name": "delegate_coding_task",
                "arguments": {"__parse_error__": "Unterminated string starting at: line 1 column 16"},
            }
        ]
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    session._on_speech_end(SpeechEnd(audio=__import__("numpy").zeros(8000, dtype="float32"), duration_ms=500, voiced_ms=480, frame_count=16, probability=0.1))
    assert await wait_for(lambda: "assistant.final" in conn.types())
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert "lost the task details" in final["text"]
    assert "didn't catch enough" not in final["text"]
    assert harness.submitted == []
    await session.close()


@pytest.mark.asyncio
async def test_harness_completion_is_spoken_as_an_announcement(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    harness.queue.put_nowait({"type": "harness.task", "task": {"id": "task-001", "status": "completed", "verdict": "PASS", "result": "I added farewell and the tests pass."}})
    assert await wait_for(lambda: "speech.end" in conn.types())
    begin = next(e for e in conn.events if e["type"] == "speech.begin")
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert final["text"].startswith("Task complete")
    assert "Review says PASS" in final["text"]
    assert conn.audio
    await session.handle_control({"type": "playback.ended", "generation": begin["generation"]})
    assert await wait_for(lambda: session._announcement is None and conn.events[-1].get("type") == "state" and conn.events[-1].get("state") == "listening")
    assert any(m["role"] == "assistant" and "Task complete" in m["content"] for m in session.history)
    await session.close()
    assert harness.unsubscribed


@pytest.mark.asyncio
async def test_self_restart_request_is_spoken(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    await session._handle_harness_event({"type": "harness.restart.requested", "reason": "updated the greeting"})
    assert await wait_for(lambda: "speech.end" in conn.types())
    begin = next(e for e in conn.events if e["type"] == "speech.begin")
    final = next(e for e in conn.events if e["type"] == "assistant.final")
    assert "Restarting now" in final["text"]
    assert conn.audio
    await session.handle_control({"type": "playback.ended", "generation": begin["generation"]})
    await session.close()


@pytest.mark.asyncio
async def test_revision_round_and_unresolved_review_are_spoken_honestly(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session._handle_harness_event(
        {
            "type": "harness.task",
            "task": {
                "id": "task-001",
                "status": "remediating",
                "verdict": "FAIL",
                "reviewRound": 2,
                "maxReviewRounds": 3,
            },
        }
    )
    revision = session._announce_queue.get_nowait()
    assert "The reviewer says FAIL." in revision
    assert "Revision 2 of 3" in revision

    await session._handle_harness_event(
        {
            "type": "harness.task",
            "task": {
                "id": "task-001",
                "status": "needs_attention",
                "verdict": "CONCERNS",
                "result": "The README is fixed, but the test is still missing.",
            },
        }
    )
    finished = session._announce_queue.get_nowait()
    assert finished.startswith("Task finished, but the review still says CONCERNS.")
    assert "test is still missing" in finished
    await session.close()
    assert harness.unsubscribed


@pytest.mark.asyncio
async def test_user_speech_cancels_task_announcement(monkeypatch):
    async def fake_stream(settings, messages, metrics=None, tools=None, **kwargs):
        if False:
            yield ""

    harness = FakeHarness()
    session, conn, models, harness = make_harness_session(monkeypatch, harness, fake_stream)
    await session.handle_control({"type": "listen.start"})
    harness.queue.put_nowait({"type": "harness.task", "task": {"id": "task-001", "status": "completed", "verdict": "", "result": "Done."}})
    assert await wait_for(lambda: "speech.begin" in conn.types())
    ann_gen = next(e for e in conn.events if e["type"] == "speech.begin")["generation"]
    await session._on_speech_start(SpeechStart(probability=0.8, frame_index=32))
    assert any(e["type"] == "speech.cancel" and e["generation"] == ann_gen and e["reason"] == "barge_in" for e in conn.events)
    finals = [e for e in conn.events if e["type"] == "assistant.final" and e.get("generation") == ann_gen]
    assert finals and finals[-1]["interrupted"] is True
    assert session._announcement is None
    await session.close()
