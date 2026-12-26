"""End-to-end review loop through the real streaming HTTP parser and tools."""
import asyncio
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.agents import HarnessRuntime
from voice.config import Settings


class ScriptedModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))))
        messages = body["messages"]
        system = messages[0]["content"]
        if "Mox's Foreman" in system:
            reply = ("text", "1. Change the README greeting to hello Mox.\n2. Read the file back to verify it.")
        elif "Mox's Implementer" in system:
            revision = "review-remediation pass" in system
            if sum(1 for m in messages if m.get("role") == "tool") == 0:
                reply = (
                    "tool",
                    {
                        "path": "README.md",
                        "old_text": "hello Mot" if revision else "hello world",
                        "new_text": "hello Mox" if revision else "hello Mot",
                    },
                )
            else:
                reply = (
                    "text",
                    "Corrected the spelling after review." if revision else "Updated README.md with the new greeting.",
                )
        elif "Mox's Reviewer" in system:
            if "Previous review findings" in messages[1]["content"]:
                reply = ("text", "PASS\nREADME.md now says hello Mox; the spelling finding is resolved.")
            else:
                reply = ("text", "FAIL\nREADME.md says hello Mot instead of hello Mox. Fix the spelling.")
        else:
            self.send_error(500, "unexpected system prompt")
            return
        self._stream(*reply)

    def _stream(self, kind, payload):
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.end_headers()

        def send(obj):
            self.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        send({"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]})
        if kind == "tool":
            send(
                {
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_edit",
                                        "type": "function",
                                        "function": {"name": "edit_file", "arguments": json.dumps(payload)},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            )
            send({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        else:
            send({"choices": [{"index": 0, "delta": {"content": payload}, "finish_reason": None}]})
            send({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        send({"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


@pytest.mark.asyncio
async def test_real_sse_review_loop_remediates_to_pass(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nhello world\n", encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        settings = replace(
            Settings.from_env(),
            workspace_root=str(tmp_path),
            llm_base_url=f"http://127.0.0.1:{server.server_port}/v1",
            llm_api_key="local-test-key",
            llm_model="scripted-test",
            harness_reviewer=True,
            harness_review_rounds=3,
            harness_max_steps=6,
            harness_reasoning_effort="none",
        )
        rt = HarnessRuntime(settings)
        task = rt.submit_task("Change the README greeting from hello world to hello Mox.")
        end = asyncio.get_running_loop().time() + 8
        while task.status not in {"completed", "needs_attention", "failed", "cancelled"}:
            assert asyncio.get_running_loop().time() < end, f"task stalled in {task.status}"
            await asyncio.sleep(0.01)

        assert task.status == "completed", task.error
        assert task.verdict == "PASS"
        assert [r["verdict"] for r in task.rounds] == ["FAIL", "PASS"]
        assert task.review_round == 2
        assert (tmp_path / "README.md").read_text(encoding="utf-8") == "# Demo\n\nhello Mox\n"
        assert rt.agents["implementer"].llm_calls == 4
        assert rt.agents["reviewer"].llm_calls == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
