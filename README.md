# MOX — Voice Room + Studio

> A third chair at the desk: a local, voice-first coding buddy who can hear you, talk back, interrupt, make a plan, touch the code, test it, have a reviewer check it — and tell you what just happened.

Mox now has two faces:

- **Voice Room** — the compact 500×800 companion. Local speech in and out, an animated original broadcast head, real barge-in and typed fallback.
- **Studio** — the 1240×840 control room. Your own coding harness: Foreman → Implementer → Reviewer with a bounded fix-and-review loop, live agent cards, LLM stream, plan, diffs, approvals and a Twitch broadcast control.

Mox does **not** depend on DSH. DSH was the shortcut we considered before we had a working voice presence; it is now only an optional future adapter into Mox's native harness. The worker loop, tools, permissions, checkpoints and UI are ours.

## Screenshots

### Voice Room

![Mox asleep](docs/screenshots/mox-idle.png)
![Mox listening](docs/screenshots/mox-listening.png)
![Mox speaking](docs/screenshots/mox-speaking.png)

### Studio — the native harness

![Studio after a completed coding task](docs/screenshots/mox-studio.png)
![Studio while the Implementer is working](docs/screenshots/mox-studio-working.png)
![Mox's presence delegates a spoken/typed request to the coding team](docs/screenshots/mox-studio-voice.png)
![Approval card when a command is outside the autonomous allow-list](docs/screenshots/mox-studio-approval.png)
![Studio review loop after a failed first review and a passing revision](docs/screenshots/mox-studio-review-loop.png)

The first two Voice Room screenshots are the real Electron window. The earlier studio images are Chromium renders of the same UI driven through the real local backend, real speech models and live `qwen4` agent loops. The review-loop image is a deterministic render of the real Studio UI from `scripts/test-remediation-ui.mjs` with scripted WebSocket states (no live model call). The "Latest live run" images are from the real Electron window. The first Twitch capture below is a frame from FFmpeg's local capture; the live-verified pair is the real Studio while broadcasting and a frame decoded from Twitch's live playback.

![Frame captured from the Studio window for broadcast](docs/screenshots/mox-twitch-capture.png)
![The real Mox Studio window while broadcasting live to Twitch](docs/screenshots/mox-twitch-live-verified.png)
![A frame decoded from Twitch's live playback of Mox](docs/screenshots/mox-twitch-live-delivered.png)

### Latest live run — the LLM adding a tested feature

Captured from the visible Electron Studio window during a fresh run against the configured `qwen4` endpoint. Foreman planned the change, Implementer edited the example and its pytest file, and the independent Reviewer returned **PASS** after 137 s. The workspace now includes the `cheer(name)` function and test this run produced.

![Live Studio run: plan and Reviewer PASS](docs/screenshots/mox-live-demo-plan.png)
![Live Studio run: the two-file diff produced by the Implementer](docs/screenshots/mox-live-demo-changes.png)

## What works right now

### Voice Room

- **A face that reacts.** Original procedural 1980s-broadcast head: pointer-tracking eyes, blinks, brows, lip-sync from the actual TTS audio, listening/thinking/speaking expressions, CRT scanlines, signal rings and glitches. No image assets or cloud avatar.
- **Voice in and out, locally.** Microphone → 16 kHz PCM → Silero VAD → faster-whisper → streaming model → Kokoro-82M TTS → Web Audio. No microphone audio leaves the machine.
- **Kokoro voices.** `af_heart` (default), `af_nova`, `bf_emma`, `bf_isabella`, switchable with the **VOICE** button.
- **Real barge-in.** Start talking while Mox is speaking and its voice stops, late audio is dropped by generation ID, and the interrupted reply stays in context.
- **Natural turn-taking.** 576 ms silence endpoint, live partial captions, accurate `large-v3-turbo` final transcription, and `reasoning_effort=none` for low-latency spoken replies.
- **Always-on-top companion.** Frameless 500×800 Electron window, pin/minimise/close, global `Ctrl+Shift+Space`, typed fallback, honest `REPLY` / `BARGE` HUD.
- **Voice → coding team.** Ask Mox for real work and the presence model calls `delegate_coding_task`; the Studio team plans, edits, tests and reports back. Mox acknowledges out loud, then speaks important updates: plan ready, command failure, approval needed, a review requesting fixes, an unresolved review, and task complete/failed/cancelled.
- **Spoken updates are interruptible.** Announcements wait until nobody is talking, can be barged in on, appear in the transcript like any other Mox reply, and are kept in conversation history.
- **Speech models run offline after first download.** Only text goes to the configured model endpoint.

### Studio and Mox's native harness

- **Foreman → Implementer → Reviewer**, each with its own model context and actual tool permissions:
  - **Foreman:** read-only tools, inspects the project, returns a 2–5 step plan.
  - **Implementer:** read/list/glob/grep, exact-match `edit_file`, `write_file`, `run_command`; works until done and writes a final report. When the workspace is Mox's own project, it can also call `request_self_restart` after verified edits.
  - **Reviewer:** independent context, no edit tools; inspects diffs, can rerun tests, returns `PASS`, `CONCERNS` or `FAIL` with reasons.
- **Soft step budgets.** When an agent reaches its last allowed step it is not failed: it gets one final tool-free turn to return its plan or report from what it already gathered, and planning is advisory (if Foreman still cannot finish, the Implementer inspects the workspace directly).
- **Self-maintenance (Mox editing Mox).** The default workspace is this project, so Mox can repair her own source. After running the relevant tests, the Implementer calls `request_self_restart` with a short reason. The restart is held until the whole task ends with a clean result — completed and `PASS` (or no review needed); a failed/cancelled task or a non-PASS review skips it, and changed Python files that do not compile block it. When a restart is scheduled, the Studio shows `RESTARTING TO APPLY`, Mox says she is restarting, and the Electron shell stops the Python backend, starts a fresh one and reloads the window so the new code is running. In a plain browser (no Electron shell) Mox can only show a toast asking you to restart. A restart reuses the same workspace and `.env.local`; the in-memory conversation and task history are reset, and checkpoints under `.mox/checkpoints` remain the rollback path if a boot fails.
- **Bounded review/remediation loop.** A `FAIL` or `CONCERNS` verdict goes back to the Implementer with the concrete Review findings, not just a badge. The Implementer fixes, retests and reports again; a fresh Reviewer pass checks the updated diff and whether the earlier findings were actually resolved. This repeats until `PASS` or the budget (`HARNESS_REVIEW_ROUNDS`, default 3 total passes including the first) is spent. Each round’s report, verdict and reasons stay available in Plan. An unresolved review ends as **NEEDS ATTENTION**, never as a clean completion, and Mox says the verdict out loud. There is no automatic rollback after an unresolved review — the Changes tab and checkpoint are the recovery path.
- **One autonomous coding task at a time** for now. The endpoint's 32 slots / eight large conversations are not yet used for parallel implementers.
- **Real detail, no invented thoughts.** Agent cards show live status and activity, input/output/cached token counts, LLM steps, tool calls, context size and last latency. The LLM tab streams the actual model content (and `reasoning_content` only if the endpoint supplies it; qwen4 does not here). The activity feed logs LLM steps, tool calls, results, checkpoints, reviews and approvals.
- **Plan / Changes / Approvals / LLM tabs.**
  - Plan: your instruction, Foreman plan, and a review-loop timeline — every Implementer report and Reviewer verdict, with earlier rounds expandable. A live round shows the Reviewer checking; a remediation pass shows the Implementer working through the findings.
  - Changes: per-file unified diffs, added/removed line counts.
  - Approvals: real cards for commands outside the autonomous allow-list, with Approve and Deny.
  - LLM: current model streaming output and per-step telemetry.
- **Checkpointed workspace.** Before the first modification/command in a task, Mox snapshots source files under `.mox/checkpoints/<task>/…` (secrets, dependencies and caches excluded) and logs the checkpoint in the feed.
- **Approval-gated autonomy.** You asked for fully autonomous without the ability to destroy your computer. The actual model:
  - File tools are confined to the workspace; symlink escapes, `.env*`, keys, credentials, `.git`, `.mox`, dependency/cache folders are blocked.
  - Worker subprocesses do **not** receive app credentials; secret-looking environment variables are stripped.
  - Routine read-only git commands, tests, typechecks and test commands after an in-workspace `cd … && …` run without asking.
  - Everything else — dependency installs, pushes, arbitrary scripts, deletion — pauses for a clear approval card in Studio.
  - Known system-destructive commands (disk format, partition edits, registry writes, shutdown, firewall/Defender changes, scheduled tasks, `Format-Volume`, `Remove-Item C:\`, …) are refused outright and are **not** approvable.
  - Tool output, errors and logs are redacted for key-shaped strings.
  - Important honesty: this is strong app-level policy plus checkpoints, **not an OS-level sandbox**. Tests written by the agent run as your Windows user. A future milestone should put worker code in an isolated container/VM sandbox for a hard containment boundary.
- **Voice-friendly human-in-the-loop.** When a command needs approval, Mox says so and the Studio switches to the Approvals tab. When the Reviewer asks for fixes, Mox says which round the Implementer is on; if the review remains unresolved, the completion announcement says that instead of claiming a pass. Approval currently needs the on-screen button (voice-only approval for risky commands is intentionally not enabled).

### Twitch broadcasting

- **GO LIVE** in Studio captures the actual Studio window with FFmpeg `gdigrab`, scales/pads to 1280×720 at 30 fps, encodes H.264 + AAC, and writes FLV to `TWITCH_RTMP_URL/<TWITCH_STREAM_KEY>`.
- Default URL: `rtmps://live.twitch.tv/app`, bitrate `4500k`, key from `.env.local`. The renderer never receives the stream key.
- A silent audio track is included by default. An explicit `TWITCH_AUDIO_DEVICE` (for example `Microphone (JBL Quantum350 Wireless)`) broadcasts that microphone. **No microphone is included unless you set this.**
- UI: Twitch offline/starting/live status, live elapsed timer, **GO LIVE / STOP STREAM**, missing-key/FFmpeg errors as toasts and status title, and automatic capture-region updates when the window moves or changes between Studio and Compact.
- **Verified to Twitch's real ingest:** the Studio connected with a real stream key, Twitch reported the channel live, and a frame decoded from Twitch's HLS playback showed the running Studio at 1280×720. The live source playlist reported 1280×720 at 30 fps; a 16 s sample of eight completed HLS segments decoded as H.264 High, 1280×720, 30/1 fps, with stereo AAC at 48 kHz. Measured received bitrate averaged **4.30 Mbps** (encoder target: 4500 kbps video + 160 kbps audio; Twitch advertised a 4.71 Mbps source variant), with no stream error reported during the probe.
- **RTMPS trust fix:** FFmpeg's Windows GnuTLS build has no default CA store on this machine, so Twitch initially failed with `Peer certificate failed verification`. Mox now passes the CA bundle from the already-pinned `certifi` package to FFmpeg with `-ca_file`; certificate verification stays enabled.
- **Local capture regression:** a real Electron Studio capture also produced a 6.98 s FLV (3.19 MB), `h264` 1280×720 at 30 fps + `aac`, and the UI moved OFFLINE → LIVE → OFFLINE using a local file output.

## Start Mox

The machine is already set up in this workspace.

1. Double-click the **Mox Voice Room** shortcut on the desktop, or double-click [`Start Mox.cmd`](Start%20Mox.cmd), or run `pnpm start`.
2. Wait for the CRT splash to finish waking Kokoro and Whisper (usually 15–30 seconds; cached models start offline).
3. Click **WAKE MOX** or press **`Ctrl+Shift+Space`**, allow microphone access if Windows asks, and talk.
4. Click **STUDIO** in the title bar to open the control room. The Electron window expands to 1240×840; **COMPACT** brings the companion back.

While awake:

- **Stop Mox mid-thought:** `Esc`, click **STOP**, or start talking.
- **Type instead:** the composer at the bottom works with or without the microphone.
- **Voice:** **VOICE** cycles Heart → Nova → Emma → Isabella.
- **Fresh context:** **NEW** or “new conversation”. **“Go to sleep”** ends a voice session.
- **Pin/unpin:** the amber pin button toggles always-on-top. Minimise and close are beside it.

### Asking for coding work

- **By voice:** say something like “Mox, in the harness smoke example, add a function called celebrate that returns Hooray plus the name. Add a test and run the tests.”
- **From the compact text box:** same thing — the presence model receives the `delegate_coding_task` tool.
- **Directly in Studio:** type an assignment in **ASSIGNMENT** and press **START TASK** (or Enter). This bypasses the presence model and hands the task straight to Foreman.
- Watch: Foreman plans → Implementer edits/tests → Reviewer checks. A non-passing review sends the Implementer back with the findings, and the next Reviewer pass verifies the fix. Use the tabs to inspect the round history, diffs, any approvals and the live LLM stream.
- If Mox asks for approval, click **APPROVE** or **DENY** in the Approvals tab. **CANCEL** stops the active task and its subprocesses.
- Task limits: one running task, max 18 Implementer steps per pass, max 8 Foreman steps (`HARNESS_FOREMAN_STEPS`, 2–20), max 5 Reviewer steps, 3 review passes by default (`HARNESS_REVIEW_ROUNDS`, 1–5), and a 120 s default command timeout (5–300 s per command).

### Twitch setup

Add to `.env.local` (never to a chat or committed file):

```dotenv
TWITCH_STREAM_KEY=your_stream_key_here
# Optional — include this microphone in the broadcast; omit for silent audio:
# TWITCH_AUDIO_DEVICE=Microphone (JBL Quantum350 Wireless)
```

- **`TWITCH_STREAM_KEY`** is required. Put the key after `=` with **no leading `#`**; a line beginning with `#` is treated as a comment and ignored. Restart Mox after editing.
- **`TWITCH_AUDIO_DEVICE`** is optional. Leave it commented out for the default silent audio track. To broadcast a microphone, uncomment the line and use the device's exact name from `ffmpeg -hide_banner -list_devices true -f dshow -i dummy` (the names marked `(audio)`). On this machine those include `Microphone (JBL Quantum350 Wireless)`, `Microphone (SPCA2650 AV Camera)`, `Microphone (POROSVOC)`, and `Microphone (High Definition Audio Device)`.
- The microphone option adds **your microphone only**; Mox's synthesized voice is not mixed into the Twitch audio yet. Keep it commented out if you want a silent track.

Restart Mox, open Studio, and click **GO LIVE**. Keep the Studio window visible while broadcasting. Twitch's stream title/category are not set through RTMP; use your Twitch dashboard for those.

## Setup from a clean checkout

Requirements on Windows: Node.js 20+, pnpm, [uv](https://docs.astral.sh/uv/), an NVIDIA GPU with a working driver (tested on an RTX 3060 12 GB), about 8–9 GB free disk space, and — only for Twitch — FFmpeg 7+ on `PATH` (this machine has FFmpeg 9.1 with libx264 and dshow).

```powershell
pwsh -ExecutionPolicy Bypass -File scripts\setup.ps1
# edit .env.local with your endpoint, model and key
pnpm start
```

The first launch downloads three model repositories into `data/hf` (about 2.1 GB). After that, Whisper/Kokoro start in offline mode. `.env.local` is ignored by git; use `.env.example` as the template.

> **Not packaged as an installer yet.** `Start Mox.cmd`, the desktop shortcut and `pnpm start` run directly from this workspace.

## How it works

### Presence loop

```
microphone (Electron/Chromium, echo-cancelled, 16 kHz)
     │ AudioWorklet → 512-sample PCM16 frames over localhost WebSocket
     ▼
Silero VAD ─► speech start ─► cancel model/TTS + flush browser playback   (barge-in)
     ├─ in speech: distil-small.en partial captions
     └─ after 576 ms silence: large-v3-turbo final transcript
                                  │
                                  ▼
            local OpenAI-compatible /chat/completions (stream + optional tools)
                                  │
                     SpeechChunker (sentences/clauses)
                                  │
                                  ▼
                Kokoro-82M TTS on CUDA → 24 kHz PCM frames
                                  │ generation-tagged binary frames
                                  ▼
                 Web Audio gapless scheduler → headset → mouth/brow/glow
```

### Native harness loop

```
voice presence / Studio assignment
             │  delegate_coding_task  or  START TASK
             ▼
        HarnessRuntime (one active task)
          ├─ Foreman       read-only tools + qwen4 context A → plan
          ├─ Implementer   read/edit/write/test tools + qwen4 context B → report
          └─ Reviewer      read/diff/test tools + qwen4 context C → PASS/CONCERNS/FAIL
             │
             ├─ ToolRuntime: workspace guard, secret redaction, checkpoint, approvals
             ├─ /ws/harness → Studio: agent cards, plan, diffs, approvals, activity, LLM stream
             └─ VoiceSession listener → short spoken updates (queued, barge-in aware)
```

Source map:

- `harness/safety.py` — workspace and secret boundaries, checkpoint store, command policy.
- `harness/tools.py` — tool schemas/execution, exact edits, diffs, bounded command runner.
- `harness/model.py` — streaming OpenAI-compatible chat with incremental tool calls.
- `harness/agents.py` — task lifecycle, Foreman/Implementer/Reviewer loops, approvals, events.
- `harness/twitch.py` — FFmpeg capture + Twitch RTMP output and status.
- `voice/session.py` — presence turn state, barge-in, delegation, spoken task updates.
- `src/studio.js` — Station control-room UI over `/ws/harness`.
- `src/avatar.js`, `src/audio.js`, `src/audio-capture.worklet.js`, `src/app.js` — Voice Room.
- `electron/main.cjs` — always-on-top window, compact/studio resizing, local backend lifecycle, permissions, per-launch token.

Secrets stay in `.env.local`; the backend reads them, the renderer never does. `.mox/checkpoints` contains source snapshots (credentials excluded) — treat it as project data.

## Verified on this machine

RTX 3060 12 GB, 22 logical CPUs, Windows 11, qwen4 through the local endpoint.

| Check | Result |
|---|---|
| Cold wake: models loaded + warmed on GPU | 14–30 s typical (one 51 s run under load) |
| TTS speed after warm-up | RTF ≈ 0.16 (~6× faster than real time); first phrase ~0.2–0.3 s |
| Final speech recognition, 4 s utterance | 333 ms |
| Spoken voice reply, concise prompt | 21 words / 2 sentences / 7.7 s audio; 1.93 s from end of speech to first audio (576 ms endpoint + 333 ms STT + 1.03 s model/TTS) |
| Barge-in, second speech onset → cancel | **130.8 ms** |
| Native coding task #1 (Studio, direct) | **75 s**; 2 files changed; `2 passed`; Reviewer independently reran tests; **PASS** |
| Native coding task #2 (through the presence model) | **150 s**; voice presence called `delegate_coding_task`, ack “On it. I'll take a look.”, plan ready and task complete spoken; 3 tests pass; Reviewer **PASS** |
| Fresh live demo (visible Electron Studio) | **137 s**; `cheer(name)` + pytest added; 2 files changed; **4 passed**; Reviewer **PASS**, 1/3 rounds; 0 console/page errors |
| Studio UI | 4 agent cards; plan/changes/approvals/LLM tabs; no console/page errors in live runs |
| Review/remediation loop | Scripted end-to-end through the real streaming parser and tool runtime: round 1 **FAIL** → Implementer fixes → round 2 **PASS**. Budget-exhausted **CONCERNS** ends **NEEDS ATTENTION**. Deterministic Edge check covers reviewing, fixing, round history, PASS and unresolved UI with no page/console errors. |
| Twitch live ingest | Channel live; Twitch HLS decoded at **1280×720, 30 fps, H.264 High + stereo AAC 48 kHz**; **4.30 Mbps** average measured over 16 s; encoder target 4500k video + 160k audio; TCP/TLS connection stable |
| Twitch local capture | 6.98 s local FLV, 3.19 MB, H.264 1280×720 @ 30 fps + AAC; LIVE → STOP → OFFLINE verified in real Electron |
| Backend test suite | **37 passed** (`voice/tests` + `harness/tests`) |
| Electron shell | Always-on-top, pin toggle, global shortcut registered, voice switch, fake-mic wake/sleep, clean close (backend stops) |

The real speech-to-speech voice test used synthesized microphone speech through the actual backend + local speech models. The voice-delegation test drove the presence model through the same `/ws` text path while exercising the real harness; it did not use a physical headset.

### A note about the local model endpoint

The qwen4 endpoint was fast when first tested, then became busy for a while with unrelated long-running requests (several 30k–700k-token jobs); chat requests queued past a 30–45 s test timeout. It later became responsive again and the final live tests all ran normally. Mox does not control that queue. When the endpoint is busy, Studio stays in its thinking/working state and voice turns can sit in **THINKING**; use **STOP**/**CANCEL** or wait. Point `LLM_BASE_URL` in `.env.local` at another OpenAI-compatible endpoint to use a different box. There is no automatic fallback model yet.

## Tests

```powershell
pnpm test:python             # 37 backend tests: voice, safety, tools, agents/review loop, Twitch
pnpm test:ui                 # real Electron: launch, always-on-top, pin, voice switch, fake-mic wake, clean close
pnpm test:remediation-ui     # deterministic Edge render of review → fix → PASS / NEEDS ATTENTION
```

Live UI/backend checks. Start a backend on port 8765 with `VOICE_ROOM_TOKEN=local-dev-token` first (command at the end of this block):

```powershell
# optional deterministic model for fast UI-only checks:
pnpm mock:llm                # terminal 1 — 127.0.0.1:8091, not used by the app by default

node scripts\test-studio.mjs             # real Studio task against the live backend (qwen4)
node scripts\test-voice-delegation.mjs   # presence tool → coding team → spoken updates
node scripts\test-electron.mjs           # Electron shell verification on port 8767
node scripts\test-twitch-electron.mjs    # real Electron Studio capture to a local FLV (no Twitch key needed)
```

Some live scripts expect the backend URL `http://127.0.0.1:8765` with token `local-dev-token` and rewrite files under `examples/harness-smoke`. Start a backend for these checks with:

```powershell
$env:VOICE_ROOM_TOKEN = 'local-dev-token'; $env:PYTHONUNBUFFERED = '1'
.venv\Scripts\python.exe -m voice.server
```

`test-twitch-electron.mjs` sets its own `TWITCH_STREAM_KEY=localtest` and a local file output path for the FFmpeg test; nothing is sent to Twitch.

## Configuration

All settings are read from `.env.local` (existing process environment variables win). Common ones:

| Variable | Default | Purpose |
|---|---|---|
| `LLM_BASE_URL` | — | OpenAI-compatible base URL; Mox appends `/chat/completions` |
| `LLM_API_KEY` | — | Bearer key; stays in the backend |
| `LLM_MODEL` | `qwen4` | Model id |
| `LLM_MAX_TOKENS` | `220` | Upper bound for a spoken presence reply; tool-call turns always get at least 1024 tokens so a full delegation instruction fits in the JSON arguments |
| `ASSISTANT_NAME` | `Mox` | Character name |
| `TTS_VOICE` | `af_heart` | `af_heart`, `af_nova`, `bf_emma`, `bf_isabella` |
| `TTS_SPEED` | `1.03` | 0.75–1.3 |
| `ENDPOINT_SILENCE_MS` | `576` | Pause that ends your spoken turn |
| `MOX_WORKSPACE` | this project | Project folder the coding harness may read/edit/test |
| `HARNESS_MAX_STEPS` | `18` | Implementer model-step budget |
| `HARNESS_FOREMAN_STEPS` | `8` | Foreman inspection budget (2–20); at the last step it gets one tool-free turn to return the plan |
| `HARNESS_REVIEWER` | `true` | Run independent Reviewer when files changed |
| `HARNESS_REVIEW_ROUNDS` | `3` | Max Implementer→Reviewer passes per task (clamped to 1–5); non-passing rounds send findings back to the Implementer |
| `HARNESS_REASONING_EFFORT` | `low` | Worker model reasoning effort (presence uses `none`) |
| `TWITCH_STREAM_KEY` | empty | Twitch stream key; required for GO LIVE |
| `TWITCH_RTMP_URL` | `rtmps://live.twitch.tv/app` | Twitch ingest base URL |
| `TWITCH_BITRATE` | `4500k` | Video bitrate |
| `TWITCH_AUDIO_DEVICE` | empty | Optional DirectShow microphone name; empty = silent track |
| `VOICE_PORT` | `8765` | Local UI/WebSocket port |

## Known limits / next layer

1. **One task at a time; parallel implementers are not built yet.** Review/remediation is sequential within a task. The architecture and endpoint capacity support more; the next step is a worker pool with per-task scope and independent worktrees or checkpoints.
2. **Review remediation is bounded and same-workspace; it does not auto-rollback.** The Implementer and Reviewer share files and only one reviewer thread runs, so a revision can affect code outside the immediate finding. Mox checkpoints the workspace once before the first change but does not automatically restore it after an unresolved review; the final `FAIL`/`CONCERNS` is shown in round history and ends as **NEEDS ATTENTION**. Use Changes or the checkpoint to recover. A review-budget change applies to new tasks after restart.
3. **No browser or vision tools yet.** The endpoint advertises image/video input, but Mox does not attach screenshots to worker context. Web search/fetch and Playwright are future tools.
4. **No wake word.** The attention gate is the button or `Ctrl+Shift+Space`; once awake, Mox listens until sleep. The mic is off while asleep (task announcements still speak if the Studio is connected).
5. **Voice-only approval is intentionally not enabled.** Risky commands need the Studio Approvals button.
6. **The face is stylized, not photoreal.** It is alive through timing, eyes, brows, mouth and audio envelopes — an original Max-inspired broadcast head.
7. **Real JBL headset echo cancellation is still unverified.** The fake-microphone Electron test proves capture/permissions; the barge-in test proves backend reaction in 131 ms. Try yours with the JBL headset; if Mox interrupts itself on speaker echo, use the boom mic.
8. **Twitch stream audio is silent or your microphone.** Routing Mox's TTS into the Twitch mix without broadcasting the user's mic is not built yet. Real RTMPS ingest with a key is verified; Twitch's stream title/category still need to be set in the Twitch dashboard.
9. **Strong guardrails, not a hard OS sandbox.** See the safety section above. Untrusted agent-authored test code still runs as your Windows user. Add container/VM isolation before letting Mox loose on untrusted repositories or prompts.
10. **Model endpoint is a dependency.** No automatic fallback. If qwen4 is congested, voice/agents wait or error; cancel and retry, or configure another endpoint.
11. **Electron runs with `--no-sandbox` on this machine.** Electron 43's Chromium sandbox crashed on startup here; the renderer is local-only, context-isolated, has no Node integration and loads a token-protected localhost page. Revisit this when packaging.
12. **Not packaged as an installer.**

The product brief and detailed roadmap are in [`docs/DESIGN.md`](docs/DESIGN.md).
