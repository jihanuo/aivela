"""Synthetic segmented speech, Windows local recognition and disposable window.

The phrase boundaries are supplied by the fixture. No user input is captured.
"""
import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/"src"), str(ROOT/"tests/aivela")]
from test_v35_bound_live import fixture, HEADER, Session
from aivela.integration.live_capture import LiveServices
from aivela.integration.blank_lease import BlankTestPort
from aivela.integration.clause_gate import Segment
from freefall.computer_use import ComputerUseGateway


FORM = """
using System;
using System.Windows.Forms;
class TestWindow : Form {
  protected override bool ShowWithoutActivation { get { return true; } }
  [STAThread] static void Main() {
    var win = new TestWindow {Text="Aivela isolated blank fixture", Width=310, Height=140};
    win.Shown += (s,e) => {win.Refresh(); Console.WriteLine("painted"); Console.Out.Flush();};
    var timer = new Timer {Interval=12000};
    timer.Tick += (s,e) => win.Close();
    timer.Start();
    Application.Run(win);
  }
}
"""


def trim(pcm):
    samples = array("h", pcm)
    indices = [i for i,v in enumerate(samples) if abs(v)>240]
    return samples[max(0,indices[0]-960):indices[-1]+960].tobytes()


async def exercise(root):
    exe = root/"BlankFixture.exe"
    (root/"Blank.cs").write_text(FORM,encoding="utf8")
    csc = Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([csc,"/nologo","/target:winexe","/r:System.Windows.Forms.dll",
                    "/out:"+str(exe),root/"Blank.cs"],check=True)
    ps = ["powershell.exe","-NoProfile","-ExecutionPolicy","Bypass","-File",str(Path(__file__).with_name("v35_pcm.ps1"))]
    clips = [trim(base64.b64decode(line)) for line in subprocess.check_output(ps+["generateP4"]).splitlines()]
    pcm = b"".join(clips)
    recognizer = await asyncio.create_subprocess_exec(*ps,"listenP4",stdin=asyncio.subprocess.PIPE,
                                                      stdout=asyncio.subprocess.PIPE)
    async def decode(raw):
        recognizer.stdin.write(base64.b64encode(raw)+b"\n")
        await recognizer.stdin.drain()
        return base64.b64decode(await asyncio.wait_for(recognizer.stdout.readline(),8)).decode()
    assert (await recognizer.stdout.readline()).strip()==b"ready"
    recognized = [await decode(clip) for clip in clips]
    class Stream:
        def __init__(self, session, uid, epoch):
            self.uid, self.words = uid, []
        async def preview_local(self, sample):
            for clip in clips[len(self.words):]:
                if clip not in sample:
                    break
                self.words.append(recognized[len(self.words)])
            return "".join(self.words)
        def confirmed_segment(self):
            start = owner.voice_turns.vad.utterance().index(clips[1])//2
            return Segment(self.uid,start,start+len(clips[1])//2,True,True)
        async def transcribe_local(self, sample):
            return await self.preview_local(sample)
        async def close(self):
            pass
        async def cancel(self, reason):
            pass

    window = None
    painted = None
    class Driver:
        generation = "local-test"
        async def invoke(self, target, element, action, args, **kw):
            nonlocal window
            assert window is None and action=="launch" and args=={"path":str(exe)}
            window = await asyncio.create_subprocess_exec(str(exe),stdout=asyncio.subprocess.PIPE)
            return {"ok":True}
    async def first_frame():
        nonlocal painted
        import win32gui, win32process
        if (await window.stdout.readline()).strip()!=b"painted":
            return False
        handles = []
        def visit(hwnd, _):
            if win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1]==window.pid:
                handles.append(hwnd)
        win32gui.EnumWindows(visit,None)
        if not any(win32gui.GetWindowText(h)=="Aivela isolated blank fixture" for h in handles):
            return False
        painted = time.monotonic()
        return True
    owner, model, c, server, slot = fixture()
    owner.mode, owner.modes, owner.consent = "drive", {"drive"}, True
    owner.live_starts, owner.cfg = 0, SimpleNamespace()
    owner.clock = SimpleNamespace(now=time.monotonic)
    hook = owner.voice_turns.router.hook
    gw = server.computer_use = ComputerUseGateway(Driver(), authorize=hook._make_authorize(slot),
                                                 authorize_write=hook._make_authorize_write(slot))
    gw._started = True
    original_act = gw.act
    async def traced_act(*args, **kwargs):
        try:
            result = await original_act(*args, **kwargs)
            print("launch result", result, flush=True)
            return result
        except Exception as exc:
            print("launch exception", repr(exc), flush=True)
            raise
    gw.act = traced_act
    gw.capture_target = lambda: ("fixture",1)
    gw.target_matches = lambda anchor: anchor == ("fixture",1)
    port = BlankTestPort(exe,hashlib.sha256(exe.read_bytes()).hexdigest(),decode_again=decode,
                         consent=lambda gen: gen==1,absent=lambda: window is None,first_frame=first_frame)
    audio = SimpleNamespace(identity=lambda: ("replay",1), authorized=lambda s:s is owner,
                            clean=lambda data:data,capture_epoch=1,close=AsyncMock())
    slot.holder["live_capture_factory"] = LiveServices(lambda _:audio,SimpleNamespace(open=Stream),True,port)
    async def submit(text,task_id):
        model.prompts.append(text)
        return {"task_id":task_id,"session_id":"fixture"}
    model.submit = submit
    try:
        await Session.live_start(owner,"aivela-local:1")
        assert owner.live
        start = time.monotonic()
        for i, offset in enumerate(range(0,len(pcm)+28800,960)):
            await asyncio.sleep(max(0,start+i*.02-time.monotonic()))
            owner.media(HEADER.pack(2,i*.02,i)+pcm[offset:offset+960].ljust(960,b"\0"))
        if owner.transcription:
            await owner.transcription
        assert painted and owner.live.task and len(model.prompts)==1, (port.used,painted,owner.events[-2:])
        assert "查看" in model.prompts[0] and "新任务打开空白测试应用" not in model.prompts[0]
        end = max(i for i,v in enumerate(array("h",pcm)) if abs(v)>240)/24000
        result = dict(segmentation="synthetic fixture",recognizer="System.Speech limited grammar",
                      app="isolated WinForms",tail_backend="fixture",duration_ms=round(end*1000),
                      visible_ms=round((painted-start)*1000),lead_ms=round((start+end-painted)*1000))
        assert result["lead_ms"]>0 and slot.starting==0
        print(result)
        Path("build/v35/p4-early.json").write_text(json.dumps(result,indent=2),"utf8")
    finally:
        await Session.live_stop(owner)
        recognizer.stdin.close()
        await recognizer.wait()
        if window and window.returncode is None:
            window.terminate()
            await window.wait()


if __name__=="__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(exercise(Path(folder)))
