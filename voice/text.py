"""Prompt and speech-chunking utilities (no model dependencies)."""
from __future__ import annotations

import re


VOICE_DELEGATE_TOOL = {
    "type": "function",
    "function": {
        "name": "delegate_coding_task",
        "description": (
            "Hand a real task to Mox's autonomous coding team in the local project workspace. "
            "Use this ONLY when the user wants actual work performed in their project: adding, changing, "
            "fixing, debugging, testing, refactoring or removing code, inspecting project files, running "
            "project tests, or building a feature. Never use it for general programming advice, explanations, "
            "casual conversation, or questions you can answer yourself. Pass one complete, self-contained "
            "instruction that includes any files or details the user mentioned."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "instruction": {
                    "type": "string",
                    "description": "Complete self-contained coding task for the coding team, including paths and acceptance criteria.",
                }
            },
            "required": ["instruction"],
            "additionalProperties": False,
        },
    },
}


def build_system_prompt(name: str, has_hands: bool = False) -> str:
    return (
        f"You are {name}, the user's local voice-first coding buddy. "
        "You are sharp, warm, quick, and a little playful: a brilliant friend leaning over the desk, "
        "not a corporate assistant. You have opinions and you push back respectfully when the user's "
        "approach seems wrong, but you are never condescending. "
        "HARD SPOKEN-LENGTH LIMIT: every reply must be ONE or TWO sentences and 30 words or fewer. "
        "Never write a third sentence. Give ONE idea, the most useful one, then stop. Do not stack "
        "suggestions or ask two questions. If the topic needs more, say the core point and add "
        "\"Want the rest?\" — all inside the same 30-word budget. "
        "Right-length examples: \"Nice fix. Add a stress test that hammers that old race window "
        "and let's write it together?\" / \"Good question. Name things after what they mean, "
        "not how they work.\" Match that length and rhythm, not the literal topics. "
        "Every reply is read aloud by a speech synthesizer. Write clean spoken English: no markdown, "
        "asterisks, headings, bullet lists, emoji, code blocks, or URLs. If the user asks for code or a "
        "long explanation, give a short spoken version and offer the detail in the transcript. "
        f"Never call yourself an AI language model; you are {name}. "
        "Show a little personality and react like a real partner, without overdoing jokes. "
        "Ask a useful follow-up when it feels natural. "
        + (
            "You now have hands through the Studio: when the user asks for real work in their local project, "
            "call delegate_coding_task with a complete instruction. Do NOT call it for general coding advice, "
            "explanations or casual chat — answer those directly yourself. Never say you cannot edit files. "
            "If you call delegate_coding_task, also say one brief, natural acknowledgement under twelve words "
            "and nothing else; the coding team will report back through the Studio. You can keep chatting "
            "with the user while the team works. You can repair yourself too: when the workspace is your own "
            "project, the Implementer edits your code and can schedule a self-restart after the task passes review."
            if has_hands
            else "Right now you can talk but cannot edit files or run tools; if asked to change code, say that "
            "your hands are not wired up yet and that voice came first."
        )
    )


# Sentence-terminating punctuation followed by whitespace. We avoid splitting inside
# a number ("3.14") or after a short initial ("J. K.").
_SENTENCE_END = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)")
_CLAUSE_END = re.compile(r"[,;:—]+[\"'”’)\]]*(?=\s)")
_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e", "fig", "no",
}
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D\U000020E3]"
)
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:[^)]+)\)")
_RAW_URL = re.compile(r"https?://\S+")
_INLINE_CODE = re.compile(r"`([^`]*)`")
_FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)


def clean_for_speech(text: str) -> str:
    """Turn a model's chat text into something worth reading aloud."""
    if not text:
        return ""
    out = _FENCED_CODE.sub(" I've put the code in the transcript. ", text)
    out = _MD_LINK.sub(r"\1", out)
    out = _RAW_URL.sub("the link", out)
    out = _INLINE_CODE.sub(r"\1", out)
    out = out.replace("**", "").replace("__", "").replace("~~", "")
    out = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", out)
    out = re.sub(r"(?m)^\s*[-*+]\s+", "", out)
    out = re.sub(r"(?m)^\s*\d+[.)]\s+", "", out)
    out = _EMOJI.sub("", out)
    out = out.replace("&", " and ").replace("—", " — ").replace("–", " to ")
    out = re.sub(r"[*_#>|]+", " ", out)
    out = re.sub(r"\s+", " ", out)
    out = re.sub(r"\s+([,.!?;:])", r"\1", out)
    return out.strip()


class SpeechChunker:
    """Incrementally cut streaming model text into speakable phrases.

    We want TTS to start before a whole paragraph is generated, without making
    the speech sound like a word-by-word robot. It prefers sentence ends, uses
    a clause boundary only to unblock a long first phrase or an overlong buffer,
    and always leaves a final remainder for ``flush()``.
    """

    def __init__(self, max_chars: int = 190, first_clause_chars: int = 26, clause_chars: int = 70) -> None:
        self._buf = ""
        self._max_chars = max_chars
        self._first_clause_chars = first_clause_chars
        self._clause_chars = clause_chars
        self._emitted = 0

    @property
    def pending(self) -> str:
        return self._buf

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        chunks: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            raw, self._buf = self._buf[:cut], self._buf[cut:].lstrip()
            cleaned = clean_for_speech(raw)
            if cleaned:
                chunks.append(cleaned)
                self._emitted += 1
        return chunks

    def flush(self) -> list[str]:
        raw, self._buf = self._buf, ""
        cleaned = clean_for_speech(raw)
        if not cleaned:
            return []
        self._emitted += 1
        return [cleaned]

    def _find_cut(self) -> int | None:
        buf = self._buf
        stripped = buf.lstrip()
        if not stripped:
            return None

        # Sentence endings are always safe once something is there to say.
        for m in _SENTENCE_END.finditer(stripped):
            end = m.end()
            if end >= 8:
                return len(buf) - len(stripped) + end

        threshold = self._first_clause_chars if self._emitted == 0 else self._clause_chars
        if len(stripped) >= threshold:
            clause = None
            for m in _CLAUSE_END.finditer(stripped):
                if m.end() >= threshold:
                    clause = m.end()
                    break
            if clause is not None and clause < self._max_chars:
                return len(buf) - len(stripped) + clause

        if len(stripped) > self._max_chars:
            window = stripped[: self._max_chars]
            split = max(window.rfind(" "), window.rfind(","), window.rfind(";"))
            if split < 40:
                split = self._max_chars
            return len(buf) - len(stripped) + split + 1

        return None


_ABBREV_RE = re.compile(r"\b(" + "|".join(re.escape(a) for a in sorted(_ABBREVIATIONS, key=len, reverse=True)) + r")\.$", re.I)


def sentence_looks_unfinished(text: str) -> bool:
    """Cheap endpoint hint used only to avoid cutting off an obvious trailing thought."""
    t = text.strip().lower()
    if not t:
        return True
    if _ABBREV_RE.search(t):
        return True
    return t.endswith((" and", " but", " or", " because", " so", " if", " when", " while", " with", " to", " of", " the", " a", " an", " my", " your"))


def is_control_phrase(text: str) -> str | None:
    """Recognize small spoken commands before they reach the chat model."""
    t = re.sub(r"[^a-z\s]", "", text.lower()).strip()
    t = re.sub(r"\s+", " ", t)
    if t in {"stop", "stop talking", "shut up", "be quiet", "quiet", "silence", "enough", "hold on", "wait"}:
        return "interrupt"
    if t in {"go to sleep", "sleep", "goodnight", "good night", "stand by", "that's all", "thats all"}:
        return "sleep"
    if t in {"new conversation", "start over", "forget this conversation", "reset conversation", "clean slate"}:
        return "reset"
    return None


def fit_history(history: list[dict], max_messages: int, max_chars: int) -> list[dict]:
    """Keep the newest complete turns that fit a simple character budget."""
    out: list[dict] = []
    used = 0
    for m in reversed(history):
        text = str(m.get("content", ""))
        if len(out) >= max_messages or used + len(text) > max_chars:
            break
        if m.get("role") not in {"user", "assistant"}:
            continue
        out.append({"role": m["role"], "content": text})
        used += len(text)
    out.reverse()
    # Do not begin the context with an orphan assistant message.
    while out and out[0]["role"] == "assistant":
        out.pop(0)
    return out
