"""Real pinned OpenCode process and V1 HTTP, deterministic loopback model, no desktop tools."""
import asyncio
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest

from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.runtime.opencode.client import OpenCodeClient
from aivela.runtime.opencode.server import OpenCodeServer, ServerConfig
from test_p4_mainline import setup, speak, Session


@pytest.mark.skipif(not os.getenv("AIVELA_OPENCODE_BIN"), reason="requires isolated OpenCode binary")
def test_live_steer_against_opencode(tmp_path):
    started, release = Event(), Event()
    received = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size < 2_000_000:
                return self.send_error(400)
            data = json.loads(self.rfile.read(size))
            messages = str(data.get("messages", []))
            if "查看表格" in messages:
                started.set()
                received.append(("改为华南订单" in messages, "returned control" in messages))
                release.wait(25)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in [({"role":"assistant","content":"OK"}, None), ({}, "stop")]:
                packet = {"id":"chatcmpl-test", "model":"test", "created":1,
                          "object":"chat.completion.chunk",
                          "choices":[{"index":0, "delta":delta, "finish_reason":finish}]}
                self.wfile.write(b"data: "+json.dumps(packet).encode()+b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    http = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    async def run():
        cfg = ServerConfig(os.environ["AIVELA_OPENCODE_BIN"], tmp_path/"work", tmp_path/"cfg", tmp_path/"data")
        cfg.config_dir.mkdir()
        url = f"http://127.0.0.1:{http.server_port}/v1"
        (cfg.config_dir/"opencode.json").write_text(json.dumps({
            "provider": {"local": {"npm":"@ai-sdk/openai-compatible", "name":"Local",
                          "options":{"baseURL":url,"apiKey":"fixture"}, "models":{"test":{"name":"test"}}}},
            "model":"local/test", "small_model":"local/test", "enabled_providers":["local"],
            "permission":{"*":"deny"}, "tools":{"*":False},
        }), encoding="utf8")
        async with OpenCodeServer(cfg) as srv, OpenCodeClient(srv.base_url, srv.password) as client:
            owner, c, server, _, _ = await setup("新任务，查看表格", "改为华南订单")
            c.backend = OpenCodeBackend(client, provider="local", model="test")
            try:
                await speak(owner, 1)
                tid = owner.live.task
                assert tid and await asyncio.to_thread(started.wait, 12)
                sid = c.backend._state(tid).session_id
                await speak(owner, 17)
                assert c.states[tid].revision == 1
                await owner.event("input.takeover", task_id=tid, revision=1, session_generation=1, reason="click")
                assert c.bindings.binding(owner.id).frozen
                await server._control("resume", dict(task_id=tid, revision=1, command_id="resume"), None)
                assert not c.bindings.binding(owner.id).frozen
                release.set()
                async with asyncio.timeout(15):
                    while (True, True) not in received:
                        await asyncio.sleep(.1)
                history = await client.messages_v1(sid)
                assert sum(m["info"]["role"] == "user" for m in history) == 3
                assert c.backend._state(tid).session_id == sid
            finally:
                release.set()
                await Session.live_stop(owner)
                await c.backend.close()
    try:
        asyncio.run(run())
    finally:
        release.set()
        http.shutdown()
        http.server_close()
        thread.join(2)
