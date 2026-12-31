# Mox — design brief

## The one-line version

A voice-first collaborator that lives on screen as an original Max Headroom–inspired broadcast head, talks with you like a real coding buddy, hears the work as it happens, and can eventually act on the project through DSH.

It is not “Siri with an avatar”. It is a third chair at the desk.

## What the user asked for

- A coding buddy/partner that gives opinions, feedback and suggestions — not a command executor.
- Real-time voice that actually works as one continuous experience: both directions, interruptions, awareness, no dead air.
- The magic moment: you describe an idea out loud, and it turns into working code that looks good.
- It should feel alive: facial expressions, reactions, natural timing. The voice should be smooth, clear and female; the personality similar to Siri — capable, concise, a little witty.
- The appearance: Max Headroom from the 1980s, reimagined as an original character (not a literal copy).
- It should behave like a real developer: modify project files, run commands, have ideas, push back when there is a better way.
- It should speak up when tests fail or succeed, and be able to interject like a person in the room — while listening when you talk.
- Eventually: full coding harness abilities, vision, browser use, the works. DSH is an acceptable home for the worker.
- Practical constraints: voice stack fully local; the LLM may be local or remote; v1 is a basic Siri-like chat partner, because voice communication and the right models come first.

## Assumptions and decisions

- **Product:** personal use first; build it as something that could become a product without copying the Max Headroom likeness or Siri's voice.
- **Name:** Mox. It is short, sayable, looks good on a CRT nameplate, and stays out of trademark trouble.
- **Voice:** local Kokoro-82M, starting with `af_heart`; other voices are a click away. No cloud voice providers.
- **Ears:** Silero VAD + faster-whisper locally. Partial captions from `distil-small.en`; final transcription from `large-v3-turbo`.
- **Brain:** an OpenAI-compatible endpoint, default `http://10.0.0.169:8090/v1`, model `qwen4`, with reasoning effort set to none for conversational latency. Text only leaves the machine. The endpoint is a replaceable dependency.
- **Presence:** a standalone always-on-top Electron window rather than only a DSH page embedding, so the character can sit beside whichever coding app is in use. A thin DSH plugin later connects it to the worker.

## The architecture that avoids the usual failure

Most previous attempts failed at the handoff. The face and voice were one thing; the coding ability was another; they did not share context or timing. So Mox is split on purpose:

```
                          THE ROOM
        microphone  ───────────────────────►  face / voice / timing
                                                   │
                                                   │  short spoken updates,
                                                   │  questions, reactions
                                                   ▼
        user speech ◄────────────────────  [ presence loop ]
                                                   
                                              event stream ↑
                                              steering ↓
                                              approvals ↓
                                                   
                                          [ worker loop / DSH ]
                                          repo · shell · tests
                                          browser · vision
```

- **Presence loop** (built): streaming speech in, VAD and endpointing, low-latency chat, TTS out, interruption handling, animated face, concise persona, conversation memory.
- **Worker loop** (next): DSH sessions, tools, permissions, file edits, shell, tests, browser, vision.
- **The handshake between them** (the hard part): the worker emits meaningful events; the presence loop converts them into something human to say, at the right moment. The user's spoken reply steers the worker. This is where “it comments on the test result” and “it interrupts me because it sees a better way” will live.

### Interruption is a policy problem, not a mute button

Real-time voice is not just low latency. It is ownership of the conversational floor:

1. **Acoustic floor** — echo cancellation, VAD, speech onset detection, barge-in. Built in v1.
2. **Turn floor** — who is supposed to speak now? Silence endpointing, live captions and playback state. Built in v1.
3. **Initiative floor** — should Mox take the floor from the user because something important just happened? Not yet. This is separate from audio barge-in and must be conservative.

Proposed default initiative dial: **Balanced**. Mox may interject for a wrong assumption, a safety risk, a materially better idea, a failing test, or completed work. It uses nods and very short backchannels for ordinary agreement. It does not fill silence. A Quiet / Balanced / Chatty dial exposes the choice.

## v1 — Voice Room (built)

Done when a person can have a natural conversation with a face:

- always-on-top Mox window with titlebar controls;
- click or global shortcut to wake, stay engaged, go back to sleep;
- local streaming speech in, accurate final transcript, local voice out;
- visible partial captions and transcript;
- genuine barge-in, including task cancellation and stale-audio rejection;
- expressive procedural face: pointer-tracking eyes, blinks, brows, mouth driven by actual audio, listening/thinking/speaking states, glitches;
- typed fallback;
- voice switch, new conversation, stop, latency HUD;
- clear startup/error states, logs and tests.

Explicit non-goals for v1: file edits, DSH tools, wake word, autonomous interruptions, vision, browser, long-term memory, photoreal face, packaged installer.

## Phase 2 — Hands: DSH bridge

Add a small DSH plugin/bundle that exposes a local bridge between the running Mox app and the active DSH session:

- feed the current working directory, repo map, open file/selection, terminal and session summaries into Mox's context;
- accept spoken/typed requests in the bridge and submit them to a DSH session with the normal permission model;
- stream important DSH events to Mox: plan proposed, approval needed, file changed, test started/failed/passed, blocked, done;
- read short worker summaries aloud, without reading raw logs;
- explicit consent for anything destructive; voice confirmation is not enough for irreversible actions.

Safety posture: the worker's existing sandbox/permissions remain authoritative. Mox must not become a path around approvals. File edits should be visible as diffs in DSH, with undo possible. Voice can request a task; the worker proposes and reports.

## Phase 3 — Initiative

- Wake word and/or optional local always-listening gate, with a clear mic indicator and a physical mute.
- Initiative policy driven by worker events and conversation immediacy.
- Backchannels (“mm-hm”, nod) that do not steal the floor.
- Project memory and “what we were doing” continuity.
- Better semantic endpointing, so a thoughtful pause is not mistaken for the end of a turn.

## Phase 4 — Eyes and reach

- Screen/editor context when explicitly shared.
- Browser automation and docs lookup as worker tools.
- Multi-file planning and long-running task supervision.
- Multiple worker backends (DSH first; other CLI agents if their events can be bridged cleanly).

## Phase 5 — Fit and finish

- Packaging, auto-update, model management, onboarding.
- Voice/character settings beyond four presets.
- Optional digital-human rendering path, if the user wants more realistic than stylized.
- More robust audio-device handling and acoustic echo tuning for speakers.

## Quality gates

- Voice: measured first-audio latency, barge-in stop latency, no accidental self-interruption with the headset, no lost trailing words.
- Worker: only DSH-approved actions; every code change testable/reviewable; no invisible background edits.
- Character: expressions follow real events; no fake “I'm working on it” when nothing is happening.
- Offline: speech never calls home; endpoint usage is explicit and configurable.

## Build status — Studio / native harness milestone

After using Voice Room, the user chose to make Mox **its own harness** rather than depend on DSH, with three additions: a visually pleasing broadcast-oriented Studio, Twitch streaming, and detailed real-time views of every agent and LLM step. The local endpoint has ample slot capacity (32 slots; up to eight large conversations), so the design uses independent contexts for voice, Foreman, Implementer and Reviewer rather than one giant conversation.

### What is now built

- **Mox Core in the local backend.** One active coding task at a time, with a task record, plan, diffs, checkpoints, command inputs/outputs, per-round review history, verdict and event log. The code does not call DSH; DSH remains only an optional future worker adapter.
- **Three-agent coding team with bounded remediation.** Foreman (read-only tools, 2–5 step plan), Implementer (read/search/read/edit/write/run test loop) and an independent Reviewer that inspects the diff, re-runs tests and returns PASS / CONCERNS / FAIL. A non-PASS verdict sends concrete findings back to the Implementer for another focused pass; the next Reviewer sees the earlier findings and checks whether they were resolved. `HARNESS_REVIEW_ROUNDS` (default 3 total passes, clamped to 1–5) bounds the loop. Each agent has its own model context and live token/tool stats; each pass's report and review are kept for the task record.
- **Safe tool runtime.**
  - Paths are confined to the workspace; symlink escapes, `.env*`, keys, credentials, `.git`, `.mox`, dependency and cache directories are blocked from worker tools.
  - App credentials are stripped from worker subprocess environments.
  - A checkpoint of source files (secrets and dependencies excluded) is taken before the first modification.
  - Routine read-only git and test/typecheck commands run autonomously, including `cd <workspace dir> && python -m pytest …` chains. Anything else pauses on an explicit human approval card. System-destructive commands are refused outright, even if approval is offered.
  - Tool outputs and logs are redacted for key-shaped strings and log tails.
- **Voice as the Foreman's interface.** The presence model gets a `delegate_coding_task` tool. It delegates real project work, gives a short spoken acknowledgement, and keeps chatting. Plan-ready, failed-command, approval-needed, remediation, task-complete/failed/cancelled updates are converted into short spoken announcements (and transcript bubbles). A remediation update names the verdict and revision number; an unresolved review says “the review still says FAIL/CONCERNS” rather than claiming a clean pass. Announcements wait for the conversational floor, can be barged in on, and are preserved in conversation history.
- **Studio control room.** A compact 500×800 companion expands into a 1240×840 broadcast layout: the live face on the left; assignment bar, four agent cards (Presence, Foreman, Implementer, Reviewer), tabs for Plan / Changes / Approvals / LLM stream, and a live activity feed on the right. The Plan tab renders the review loop as expandable round cards (pending review, fix-requested, resolved, or unresolved concerns), with a status label and progress count. Every number and log line comes from the real runtime; no reasoning text is fabricated when the endpoint supplies none.
- **Twitch output path.** The Studio's GO LIVE control launches FFmpeg, captures the actual Studio window rectangle via gdigrab, scales/pads to 1280×720 at 30 fps, encodes H.264 + AAC and sends FLV to `TWITCH_RTMP_URL/<TWITCH_STREAM_KEY>` (RTMPS to Twitch by default). Audio is a silent track by default; an explicit `TWITCH_AUDIO_DEVICE` adds that microphone. Live status, elapsed timer, stop control and clear key/FFmpeg errors are in the UI. A real Electron capture wrote a 7 s local FLV at 720p30 with H.264/AAC. The real RTMPS path was then verified to Twitch's ingest: channel live, Twitch HLS delivered 1280×720 @ 30 fps H.264 High + stereo AAC with ~4.30 Mbps average received over a 16 s sample. On the Windows GnuTLS FFmpeg build, Mox passes certifi's CA bundle via `-ca_file` so TLS verification succeeds without disabling it.

### Deliberate limits of this milestone

- One coding task at a time (the eight-context capacity is not yet used for parallel implementers). Foreman + Implementer + Reviewer already use independent contexts.
- Review remediation is sequential, bounded and same-workspace. The Implementer and Reviewer share files, so a revision can touch code beyond the named finding. Checkpoints are not automatically restored after an unresolved review: FAIL/CONCERNS at the budget ends the task as NEEDS ATTENTION with full round history, leaving Changes/checkpoint as the recovery path. Parallel implementers and isolated worktrees remain future work.
- No browser tool or general vision tool yet. The model endpoint advertises image/video input, but Mox does not attach screen captures to worker work.
- Twitch audio is opt-in microphone or silent; routing Mox's own TTS into the stream (without broadcasting the user's microphone) still needs a dedicated audio tap/mixer.
- The real JBL headset's echo cancellation remains a user-machine test. Twitch ingest, the Electron window, local speech models, agent loops and FFmpeg capture are verified; Twitch audio is still silent or microphone-only (Mox TTS is not mixed in).
- The safety boundary is strong app-level policy plus checkpoints, not an OS-level sandbox around arbitrary test code the agent writes. The allow-list only auto-runs routine test/check commands; other commands require approval. Running worker code in an isolated OS container would be the next security upgrade.
