"""Exercise the real confirmation HTML in an offline browser without approving any real action."""
import argparse
import hashlib
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


def run(output):
    card = Path(__file__).resolve().parents[2] / "clients/windows-app/ui/confirm.html"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 420, "height": 310})
        page.context.set_offline(True)
        page.add_init_script("window.sent=[];window.ipc={postMessage:m=>window.sent.push(JSON.parse(m))}")
        page.goto(card.as_uri())

        def show(cid, seconds=30):
            page.evaluate("c=>window.__ffConfirm(c)", {
                "id": cid, "show": True, "language": "zh-CN", "countdown_s": seconds,
                "summary": "测试操作，目标为合成表。<b>示例</b>",
            })

        def answers():
            return page.evaluate("sent.filter(x=>x.cmd==='confirm_answer')")

        page.keyboard.down("Enter")
        show("first")
        page.keyboard.down("Enter")
        page.keyboard.up("Enter")
        assert page.evaluate("document.activeElement.id") == "card"
        assert not answers() and page.locator("#summary b").count() == 0
        page.keyboard.press("Escape")
        assert answers() == [{"cmd": "confirm_answer", "id": "first", "approved": False}]
        show("second")
        page.locator("#approve").click()
        show("second")
        page.evaluate("document.querySelector('#approve').click()")
        assert len(answers()) == 2 and answers()[-1] == {"cmd":"confirm_answer", "id":"second", "approved":True}
        show("expired", 0.05)
        page.wait_for_function("document.querySelector('#approve').disabled", timeout=3000)
        page.evaluate("document.querySelector('#approve').click()")
        assert len(answers()) == 2
        evidence = {"kind":"offline Edge, injected IPC, no Windows focus transfer",
                    "sha256":hashlib.sha256(card.read_bytes()).hexdigest(),
                    "checks":["held Enter", "plain text", "Escape refuses", "one approval per id", "expiry"],
                    "answers": answers()}
        browser.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(evidence, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)
