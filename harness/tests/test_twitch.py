from dataclasses import replace

import certifi

from harness.twitch import TwitchStream
from voice.config import Settings


class RuntimeStub:
    def publish(self, *args, **kwargs):
        pass

    def _activity(self, *args, **kwargs):
        pass


def stream(settings_extra=None):
    overrides = {
        "twitch_stream_key": "test-key",
        "twitch_rtmp_url": "rtmps://live.twitch.tv/app",
        "twitch_bitrate": "4500k",
        "twitch_audio_device": "",
        **(settings_extra or {}),
    }
    settings = replace(Settings.from_env(), **overrides)
    return TwitchStream(settings, RuntimeStub())


def test_command_captures_the_window_rectangle_and_encodes_for_twitch():
    cmd = stream()._build_command({"x": 660, "y": 24, "width": 1240, "height": 840})
    text = " ".join(cmd)
    assert "-f gdigrab" in text
    assert "-offset_x 660" in text and "-offset_y 24" in text
    assert "-video_size 1240x840" in text
    assert "-f lavfi" in text and "anullsrc" in text  # silent audio by default
    assert "libx264" in text and "-b:v 4500k" in text
    assert "aac" in text and "-f flv" in text
    assert "rtmps://live.twitch.tv/app/test-key" in text
    assert "thread_queue_size" not in text
    assert "-ca_file " in text and certifi.where() in text


def test_optional_microphone_audio_and_odd_size_rounding():
    cmd = stream({"twitch_audio_device": "Microphone (JBL Quantum350 Wireless)"})._build_command(
        {"x": 0, "y": 0, "width": 1001, "height": 701}
    )
    text = " ".join(cmd)
    assert "-f dshow" in text and "audio=Microphone (JBL Quantum350 Wireless)" in text
    assert "-video_size 1000x700" in text
    assert "anullsrc" not in text


def test_missing_key_reports_configuration_in_status_without_launching():
    settings = replace(Settings.from_env(), twitch_stream_key="", twitch_rtmp_url="rtmps://live.twitch.tv/app")
    st = TwitchStream(settings, RuntimeStub())
    status = st.status()
    assert status["state"] == "offline"
    assert status["hasKey"] is False
    assert status["available"] is False


def test_bad_bounds_are_rejected_by_command_builder():
    import pytest
    with pytest.raises(ValueError):
        stream()._build_command({"x": 0, "y": 0, "width": 50, "height": 50})
