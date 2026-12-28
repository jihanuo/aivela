"""Isolated OpenCode V1 -> local constrained Qwen -> MCP -> Gateway -> private Excel."""
import asyncio
import json
import os
import secrets
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread


def mcp():
    import http.client
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        method = msg["method"]
        result = {}
        if method == "initialize":
            result = dict(protocolVersion="2025-06-18", capabilities={"tools":{}},
                          serverInfo=dict(name="sheet", version="1"))
        elif method == "tools/list":
            result = {"tools":[dict(name="total", description="Calculate selected region in isolated sheet",
                inputSchema=dict(type="object", properties={"region":{"type":"string"}, "ticket":{"type":"string"}},
                                 required=["region","ticket"], additionalProperties=False))]}
        elif method == "tools/call" and msg["params"]["name"] == "total":
            conn = http.client.HTTPConnection("127.0.0.1", int(sys.argv[2]), timeout=15)
            conn.request("POST", "/effect", json.dumps(msg["params"]["arguments"]),
                         {"Authorization": os.environ["P4_EFFECT"]})
            response = conn.getresponse()
            result = dict(content=[dict(type="text", text=response.read().decode())], isError=response.status!=200)
            conn.close()
        print(json.dumps(dict(jsonrpc="2.0", id=msg["id"], result=result)), flush=True)


if __name__ == "__main__" and sys.argv[1:] and sys.argv[1] == "--mcp":
    mcp()
    sys.exit()

from v3_5_live_excel import local_model, Observation, PrivateWorkbook, ComputerUseGateway, TaskContext, StubDriver
from test_p4_mainline import setup, speak, Session
from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.runtime.opencode.client import OpenCodeClient
from aivela.runtime.opencode.server import OpenCodeServer, ServerConfig


async def run(root):
    assert __debug__
    infer = local_model()
    owner, controller, entry, _, _ = await setup("新任务，统计华东订单", "改为华南订单")
    loop = asyncio.get_running_loop()
    book = PrivateWorkbook()
    results, times, tickets = [], [], {}
    key, effect_key = secrets.token_hex(24), secrets.token_hex(24)
    signals = [Event(), Event(), Event()]
    ready = [asyncio.Event() for _ in signals]
    router = owner.voice_turns.router
    router.slot.runtime.active_bindings = controller.bindings
    authorize = router.hook._make_authorize_write(router.slot)
    gw = ComputerUseGateway(StubDriver(), authorize=lambda t,r: controller.states[t].revision == r,
        authorize_write=authorize, office_adapters={"excel": book}, request_confirmation=lambda _: False)

    def read():
        return book.read_range("V33","A1:C3")

    async def observe(*args, **kwargs):
        await asyncio.to_thread(read)
        return {"task_view":{"window_status":"fresh"}}
    entry.computer_use.observe = observe

    async def predict(text):
        tid = owner.live.task
        binding = controller.bindings.binding_for_task(tid)
        ctx = TaskContext(task_id=tid, task_revision=controller.states[tid].revision,
                          origin=binding.origin, attempt_id=binding.attempt_id,
                          scope_generation=binding.scope_generation)
        assert authorize(ctx)
        snap = await asyncio.to_thread(read)
        rows = tuple(map(tuple, snap["values"]))
        start = time.perf_counter()
        region = await asyncio.to_thread(infer, text, Observation((book.pid,), rows))
        times.append(round((time.perf_counter()-start)*1000))
        assert authorize(ctx) and region in text
        token = secrets.token_hex(12)
        option = "r"+str(sorted(set(row[0] for row in rows)).index(region))
        tickets[token] = (ctx, region, snap, option)
        return dict(region=option, ticket=token)

    async def effect(args):
        ctx, region, snap, option = tickets.pop(args["ticket"])
        assert authorize(ctx), "stale attempt"
        assert args["region"] == option, "tool argument changed"
        current = await asyncio.to_thread(read)
        assert current["values"] == snap["values"] and current["identity"] == snap["identity"], "sheet changed"
        total = sum(row[1] for row in snap["values"] if row[0] == region)
        result = await gw.office_act(ctx, app="excel", op="write_range",
            args=dict(sheet="V33", address="C1", values=[[total]]), expected_revision=current["revision"])
        assert result["status"] == "verified", (result["status"], result.get("reason"))
        value = (await asyncio.to_thread(read))["values"][0][2]
        assert value == total, "readback failed"
        results.append(value)
        print("Excel readback", value, flush=True)
        return value

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            auth = self.headers.get("Authorization")
            if not 0 < size < 2_000_000:
                return self.send_error(400)
            if self.path == "/effect" and auth == effect_key:
                data = json.loads(self.rfile.read(size))
                try:
                    value = asyncio.run_coroutine_threadsafe(effect(data), loop).result(12)
                except Exception as exc:
                    print("effect failed", type(exc).__name__, str(exc)[:140], flush=True)
                    loop.call_soon_threadsafe(ready[len(results)].set)
                    return self.send_error(409)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(str(value).encode())
                return
            if auth != "Bearer "+key or self.path != "/v1/chat/completions":
                return self.send_error(403)
            data = json.loads(self.rfile.read(size))
            tools = [t["function"]["name"] for t in data.get("tools",[]) if t["function"]["name"].endswith("_total")]
            messages = data["messages"]
            delta, finish = {"role":"assistant","content":"OK"}, "stop"
            if tools:
                users = [str(m["content"]) for m in messages if m["role"]=="user"]
                command = next((t for t in reversed(users) if "订单" in t), "")
                if messages[-1]["role"]=="tool" and results:
                    i = len(results)-1
                    loop.call_soon_threadsafe(ready[i].set)
                    signals[i].wait(18)
                elif command and messages[-1]["role"] != "tool":
                    text = command.split("新任务，")[-1].splitlines()[-1]
                    args = asyncio.run_coroutine_threadsafe(predict(text), loop).result(25)
                    delta = {"role":"assistant","tool_calls":[dict(index=0,id="call_"+args["ticket"],
                        type="function",function=dict(name=tools[0], arguments=json.dumps(args)))]}
                    finish = "tool_calls"
            print("provider",len(tools), messages[-1]["role"], finish, flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for content, end in [(delta,None),({},finish)]:
                packet = dict(id="chatcmpl-local", model="qwen", created=1, object="chat.completion.chunk",
                              choices=[dict(index=0, delta=content, finish_reason=end)])
                self.wfile.write(b"data: "+json.dumps(packet).encode()+b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    http = ThreadingHTTPServer(("127.0.0.1",0),Provider)
    thread = Thread(target=http.serve_forever,daemon=True)
    thread.start()
    cfg = ServerConfig(os.environ["AIVELA_OPENCODE_BIN"], root/"work", root/"cfg", root/"data")
    cfg.config_dir.mkdir()
    (cfg.config_dir/"opencode.json").write_text(json.dumps({
        "provider":{"local":{"npm":"@ai-sdk/openai-compatible","name":"Local",
            "options":{"baseURL":f"http://127.0.0.1:{http.server_port}/v1","apiKey":key},
            "models":{"qwen":{"name":"qwen","tool_call":True}}}},
        "model":"local/qwen","small_model":"local/qwen","enabled_providers":["local"],
        "permission":{"*":"deny","sheet_total":"allow"},
        "mcp":{"sheet":{"type":"local","command":[sys.executable,"-B",str(Path(__file__).resolve()),
                 "--mcp",str(http.server_port)],"environment":{"P4_EFFECT":effect_key},"enabled":True}}
    }),encoding="utf8")
    try:
        await gw.start()
        book.call(lambda app: setattr(book._book(app).Worksheets(1).Range("A1:B3"),"Value",
                                    (("华东",100),("华南",120),("华南",80))))
        async with OpenCodeServer(cfg) as srv, OpenCodeClient(srv.base_url,srv.password) as client:
            controller.backend = OpenCodeBackend(client,provider="local",model="qwen")
            await speak(owner,1)
            tid = owner.live.task
            sid = controller.backend._state(tid).session_id
            await asyncio.wait_for(ready[0].wait(),35)
            assert results == [100], results
            await speak(owner,17)
            signals[0].set()
            await asyncio.wait_for(ready[1].wait(),35)
            assert results == [100,200], results
            await owner.event("input.takeover",task_id=tid,revision=1,session_generation=1,reason="click")
            assert controller.bindings.binding(owner.id).frozen
            book.call(lambda app: setattr(book._book(app).Worksheets(1).Range("B3"),"Value",95))
            await entry._control("resume",dict(task_id=tid,revision=1,command_id="resume"),None)
            signals[1].set()
            await asyncio.wait_for(ready[2].wait(),35)
            signals[2].set()
            assert results == [100,200,215] and read()["values"][2][1]==95
            history = await client.messages_v1(sid)
            tool_count = sum(p.get("type")=="tool" and p.get("state",{}).get("status")=="completed"
                             for m in history for p in m["parts"])
            assert tool_count == 3 and len(controller.states)==1
            Path("build/v35/p4-loop.json").write_text(json.dumps(dict(
                model="Qwen2.5-0.5B-Instruct constrained region", device=infer.device, inference_ms=times,
                transport="OpenCode V1 + isolated MCP", calls=tool_count, excel=results,
                takeover="injected", asr="fixture", native=False),indent=2),"utf8")
    finally:
        for signal in signals:
            signal.set()
        await controller.backend.close()
        await Session.live_stop(owner)
        http.shutdown()
        http.server_close()
        await gw.close()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(run(Path(tmp)))
