"""Interactive Windows check. Audio stays in memory, never sent or saved."""
import argparse
from array import array
import ctypes as c
import json
from pathlib import Path
import time


def measure():
    winmm = c.WinDLL("winmm")
    if not winmm.waveInGetNumDevs():
        return {"status": "no_capture_device"}

    class Format(c.Structure):
        _fields_ = [("tag", c.c_ushort), ("channels", c.c_ushort), ("hz", c.c_uint),
                    ("rate", c.c_uint), ("align", c.c_ushort), ("bits", c.c_ushort),
                    ("extra", c.c_ushort)]

    class Header(c.Structure):
        _fields_ = [("data", c.c_void_p), ("length", c.c_uint), ("size", c.c_uint),
                    ("user", c.c_size_t), ("flags", c.c_uint), ("loops", c.c_uint),
                    ("next", c.c_void_p), ("reserved", c.c_size_t)]

    def check(operation, *args):
        code = getattr(winmm, operation)(*args)
        if code:
            raise RuntimeError(f"{operation} error {code}")

    handle = c.c_void_p()
    fmt = Format(1, 1, 24000, 48000, 2, 16, 0)
    buffer = c.create_string_buffer(144000)
    header = Header(c.addressof(buffer), len(buffer))
    check("waveInOpen", c.byref(handle), -1, c.byref(fmt), 0, 0, 0)
    args = handle, c.byref(header), c.sizeof(header)
    try:
        check("waveInPrepareHeader", *args)
        try:
            check("waveInAddBuffer", *args)
            check("waveInStart", handle)
            deadline = time.monotonic() + 5
            while not (header.flags & 1) and time.monotonic() < deadline:
                time.sleep(.025)
        finally:
            winmm.waveInReset(handle)
            check("waveInUnprepareHeader", *args)
    finally:
        winmm.waveInClose(handle)
    samples = array("h", buffer.raw[:header.size])
    peak = max(map(abs, samples), default=0)
    return dict(samples=len(samples), peak=peak, rate=24000, status=(
        "incomplete" if len(samples) < 72000 else "silent" if peak == 0 else "captured"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture", required=True, action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    options = parser.parse_args()
    try:
        result = measure()
    except RuntimeError as error:
        result = {"status": "failed", "reason": str(error)}
    options.out.write_text(json.dumps(result, indent=2), encoding="utf8")
    print(result)
    raise SystemExit(int(result["status"] != "captured"))
