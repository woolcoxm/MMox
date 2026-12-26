from voice.text import SpeechChunker, clean_for_speech, fit_history, is_control_phrase


def test_clean_for_speech_strips_markdown_and_urls():
    out = clean_for_speech("**Hello** `world` [docs](https://example.com) 😀 https://x.test")
    assert "**" not in out and "`" not in out and "http" not in out
    assert "Hello world docs" in out
    assert "the link" in out
    assert "😀" not in out


def test_chunker_emits_before_full_sentence_is_finished():
    c = SpeechChunker()
    first = c.feed("Ooh, do tell — was it hiding in your code, or did some poor edge case")
    assert first and first[0].startswith("Ooh, do tell")
    rest = c.feed(" sneak up on you?")
    rest += c.flush()
    assert "".join(first + rest).endswith("sneak up on you?")
    assert c.pending == ""


def test_chunker_handles_token_by_token_and_keeps_every_character():
    text = "Nice fix. That race condition was sneaky — good catch. Want to add a regression test?"
    c = SpeechChunker(first_clause_chars=20)
    chunks = []
    for ch in text:
        chunks.extend(c.feed(ch))
    chunks.extend(c.flush())
    joined = " ".join(chunks)
    for word in ("Nice fix", "race condition", "sneaky", "regression test"):
        assert word in joined
    assert chunks and all(chunk.strip() for chunk in chunks)


def test_chunker_never_loses_remaining_text():
    c = SpeechChunker(max_chars=80)
    text = "This is a deliberately long answer without any sentence punctuation so the chunker has to find a safe word boundary before the buffer becomes huge and starts to smell like a monologue."
    chunks = c.feed(text) + c.flush()
    assert chunks
    assert " ".join(chunks).split() == text.split()


def test_control_phrases():
    assert is_control_phrase("Stop!") == "interrupt"
    assert is_control_phrase("Go to sleep.") == "sleep"
    assert is_control_phrase("new conversation") == "reset"
    assert is_control_phrase("please fix my code") is None


def test_fit_history_respects_budget_and_drops_orphan_assistant():
    h = [
        {"role": "user", "content": "a" * 40},
        {"role": "assistant", "content": "b" * 40},
        {"role": "user", "content": "c" * 40},
        {"role": "assistant", "content": "d" * 40},
    ]
    fitted = fit_history(h, max_messages=3, max_chars=90)
    assert fitted[-1]["role"] == "assistant"
    assert fitted[0]["role"] == "user"
    assert sum(len(m["content"]) for m in fitted) <= 90

