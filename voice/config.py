"""Runtime configuration and local-only environment setup."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]

# The user's machine-wide Hugging Face cache is not writable by the app.
# Keep every downloaded voice model inside the project.
DATA_DIR = ROOT / "data"
MODEL_DIR = DATA_DIR / "hf"


def load_environment() -> None:
    """Load .env.local into the process, then point model caches at data/.

    Must run before importing torch, transformers, kokoro or faster-whisper.
    """
    env_file = ROOT / ".env.local"
    if env_file.is_file():
        for key, value in dotenv_values(env_file).items():
            if value is not None and key not in os.environ:
                os.environ[key] = value
    # Keep model caches inside the project. The machine-wide cache may be
    # read-only (as it is on the development machine), and a portable cache makes
    # the app's behaviour predictable for the next launch.
    os.environ.setdefault("MOX_HF_HOME", str(MODEL_DIR))
    os.environ["HF_HOME"] = os.environ["MOX_HF_HOME"]
    os.environ.setdefault("MOX_UV_CACHE_DIR", str(DATA_DIR / "uv-cache"))
    os.environ["UV_CACHE_DIR"] = os.environ["MOX_UV_CACHE_DIR"]
    # Some speech dependencies unpack tiny helper DLLs with tempfile. On this
    # machine Python may decide the user Temp folder is unusable and fall back
    # to the working directory. Keep those transient copies under data/ instead.
    temp_dir = DATA_DIR / "tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(temp_dir)
    os.environ["TMP"] = str(temp_dir)
    # Once all three model repositories are present in the project cache, do
    # not consult Hugging Face at runtime. The first setup remains online so it
    # can download them; every later wake works fully offline.
    hub = MODEL_DIR / "hub"
    required = (
        "models--hexgrad--Kokoro-82M",
        "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
        "models--Systran--faster-distil-whisper-small.en",
    )
    if all((hub / name).is_dir() for name in required) and os.environ.get("MOX_ALLOW_MODEL_DOWNLOAD") != "1":
        os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("DO_NOT_TRACK", "1")
    os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    assistant_name: str
    host: str
    port: int
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_temperature: float
    llm_max_tokens: int
    llm_reasoning_effort: str
    tts_voice: str
    tts_speed: float
    tts_voices: tuple[str, ...]
    stt_model: str
    stt_partial_model: str
    stt_device: str
    stt_compute_type: str
    input_sample_rate: int
    output_sample_rate: int
    frame_samples: int
    vad_threshold: float
    vad_barge_threshold: float
    vad_start_frames: int
    endpoint_silence_ms: int
    partial_interval_ms: int
    history_messages: int
    history_char_budget: int
    use_partial_stt: bool
    token: str
    tts_warmup: bool
    workspace_root: str
    harness_max_steps: int
    harness_foreman_steps: int
    harness_reviewer: bool
    harness_review_rounds: int
    harness_reasoning_effort: str
    twitch_stream_key: str
    twitch_rtmp_url: str
    twitch_bitrate: str
    twitch_audio_device: str

    @classmethod
    def from_env(cls) -> "Settings":
        load_environment()
        return cls(
            assistant_name=os.environ.get("ASSISTANT_NAME", "Mox").strip() or "Mox",
            host=os.environ.get("VOICE_HOST", "127.0.0.1"),
            port=int(os.environ.get("VOICE_PORT", "8765")),
            llm_base_url=os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8090/v1").rstrip("/"),
            llm_api_key=os.environ.get("LLM_API_KEY", ""),
            llm_model=os.environ.get("LLM_MODEL", "qwen4").strip() or "qwen4",
            llm_temperature=float(os.environ.get("LLM_TEMPERATURE", "0.65")),
            llm_max_tokens=int(os.environ.get("LLM_MAX_TOKENS", "220")),
            llm_reasoning_effort=os.environ.get("LLM_REASONING_EFFORT", "none").strip(),
            tts_voice=os.environ.get("TTS_VOICE", "af_heart").strip() or "af_heart",
            tts_speed=float(os.environ.get("TTS_SPEED", "1.03")),
            tts_voices=("af_heart", "af_nova", "bf_emma", "bf_isabella"),
            stt_model=os.environ.get("STT_MODEL", "large-v3-turbo").strip() or "large-v3-turbo",
            stt_partial_model=os.environ.get("STT_PARTIAL_MODEL", "distil-small.en").strip() or "distil-small.en",
            stt_device=os.environ.get("STT_DEVICE", "cuda").strip() or "cuda",
            stt_compute_type=os.environ.get("STT_COMPUTE_TYPE", "float16").strip() or "float16",
            input_sample_rate=16000,
            output_sample_rate=24000,
            frame_samples=512,
            vad_threshold=float(os.environ.get("VAD_THRESHOLD", "0.5")),
            vad_barge_threshold=float(os.environ.get("VAD_BARGE_THRESHOLD", "0.62")),
            vad_start_frames=int(os.environ.get("VAD_START_FRAMES", "2")),
            endpoint_silence_ms=int(os.environ.get("ENDPOINT_SILENCE_MS", "576")),
            partial_interval_ms=int(os.environ.get("PARTIAL_INTERVAL_MS", "650")),
            history_messages=int(os.environ.get("HISTORY_MESSAGES", "14")),
            history_char_budget=int(os.environ.get("HISTORY_CHAR_BUDGET", "16000")),
            use_partial_stt=_bool("USE_PARTIAL_STT", True),
            token=os.environ.get("VOICE_ROOM_TOKEN", ""),
            tts_warmup=_bool("TTS_WARMUP", True),
            workspace_root=os.environ.get("MOX_WORKSPACE", str(ROOT)),
            harness_max_steps=int(os.environ.get("HARNESS_MAX_STEPS", "18")),
            harness_foreman_steps=max(2, min(20, int(os.environ.get("HARNESS_FOREMAN_STEPS", "8")))),
            harness_reviewer=_bool("HARNESS_REVIEWER", True),
            harness_review_rounds=max(1, min(5, int(os.environ.get("HARNESS_REVIEW_ROUNDS", "3")))),
            harness_reasoning_effort=os.environ.get("HARNESS_REASONING_EFFORT", "low").strip() or "low",
            twitch_stream_key=os.environ.get("TWITCH_STREAM_KEY", "").strip(),
            twitch_rtmp_url=os.environ.get("TWITCH_RTMP_URL", "rtmps://live.twitch.tv/app").strip().rstrip("/"),
            twitch_bitrate=os.environ.get("TWITCH_BITRATE", "4500k").strip() or "4500k",
            twitch_audio_device=os.environ.get("TWITCH_AUDIO_DEVICE", "").strip(),
        )

    def public_config(self) -> dict:
        return {
            "assistantName": self.assistant_name,
            "voice": self.tts_voice,
            "voices": list(self.tts_voices),
            "speed": self.tts_speed,
            "sampleRate": self.output_sample_rate,
            "inputSampleRate": self.input_sample_rate,
            "inputFrameSamples": self.frame_samples,
            "endpointSilenceMs": self.endpoint_silence_ms,
            "llmModel": self.llm_model,
            "sttModel": self.stt_model,
            "localSpeech": True,
        }
