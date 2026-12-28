"""Offline synthetic speech, real constrained local model and private Excel instance."""
import asyncio
import json
from pathlib import Path
import time

from v3_3_runtime_local import PrivateWorkbook, StubDriver, ComputerUseGateway, TaskContext
from aivela.integration.realtime_router import Observation, RealtimeRouter


def local_model():
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    torch.set_num_threads(4)
    name = "Qwen/Qwen2.5-0.5B-Instruct"
    tok = AutoTokenizer.from_pretrained(name, local_files_only=True)
    model = AutoModelForCausalLM.from_pretrained(name, local_files_only=True).eval()

    device = "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] > 1500*1024**2 else "cpu"
    if device == "cuda":
        model.half().to(device)
    print("device", device, flush=True)

    @torch.inference_mode()
    def infer(text, snapshot):
        options = sorted(set(row[0] for row in snapshot.rows))
        prompt = f"根据用户要求，从{options}选择一个订单地区。只输出地区名称。用户：{text}"
        ids = tok.apply_chat_template([dict(role="user", content=prompt)], tokenize=False,
                                      add_generation_prompt=True)
        x = tok(ids, return_tensors="pt")
        # Score whole candidate continuations in one forward pass.
        candidates = [tok.encode(name, add_special_tokens=False) for name in options]
        batch = torch.nn.utils.rnn.pad_sequence(
            [torch.cat((x.input_ids[0], torch.tensor(c))) for c in candidates],
            batch_first=True, padding_value=tok.pad_token_id)
        start = x.input_ids.shape[1] - 1
        scores = model(batch.to(device), use_cache=False, logits_to_keep=batch.size(1)-start).logits
        means = [scores[i, :len(c)].log_softmax(-1)[range(len(c)), c].mean()
                 for i, c in enumerate(candidates)]
        return options[int(torch.stack(means).argmax())]
    infer("预热", Observation((), (("测试", 0),)))
    infer.device = device
    return infer


async def main():
    if not __debug__:
        raise RuntimeError("requires assertions")
    infer = local_model()
    book = PrivateWorkbook()
    outputs, predictions = [], []
    ctx = TaskContext("local", 0)

    async def observe():
        data = await asyncio.to_thread(book.read_range, "V33", "A1:C3")
        rows = tuple(map(tuple, data["values"]))
        return Observation((book.pid, "V33"), rows)

    async def classify(text, snap):
        start = time.monotonic()
        result = await asyncio.to_thread(infer, text, snap)
        predictions.append([result, round((time.monotonic()-start)*1000)])
        print(predictions, flush=True)
        return result

    async def write(snap, region):
        total = sum(r[1] for r in snap.rows if r[0] == region)
        data = book.read_range("V33", "A1:C3")
        if tuple(map(tuple, data["values"])) != snap.rows:
            return "changed"
        result = await gw.office_act(ctx, app="excel", op="write_range",
            args=dict(sheet="V33", address="C1", values=[[total]]), expected_revision=data["revision"])
        outputs.append(book.read_range("V33", "C1")["values"][0][0])
        return result["status"]

    router = RealtimeRouter(observe, classify, write, lambda: bool(book.pid))
    gw = ComputerUseGateway(StubDriver(), authorize=lambda tid, rev: tid=="local" and rev==0,
        authorize_write=lambda c: not router.held and not router.closed,
        office_adapters={"excel":book}, request_confirmation=lambda _:False)
    await gw.start()
    try:
        book.call(lambda app: setattr(book._book(app).Worksheets(1).Range("A1:B3"), "Value",
                                      (("华东",100),("华南",120),("华南",80))))
        from v35_bound_excel import exercise
        results = await exercise(router, book, observe)
        assert outputs == [100,200,215]
        assert book.read_range("V33","B3")["values"] == [[95]]
    finally:
        router.stop()
        await gw.close()
    report = dict(asr="System.Speech zh-CN limited grammar", speech="synthetic",
                  model="Qwen2.5-0.5B-Instruct", app="Excel COM", takeover="injected",
                  device=infer.device, predictions_ms=predictions, readbacks=outputs, control="isolated gateway",
                  blocked=True, native_host=False)
    report.update(results)
    Path("build/v35/phase3-stream.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),"utf8")


if __name__ == "__main__":
    asyncio.run(main())
