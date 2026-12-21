"""Build the Aivela / Aivie brand icon set from the vector A-mark path.

The mark is one vector outline (even-odd A / sail shape) stored in
assets/logo.svg. This script rasterises a rounded-square tile with the jade
to azure brand gradient, a soft top-left highlight and the white mark, then
writes every export the app and site use:

    assets/logo.svg, assets/favicon.svg (gradient refreshed in place)
    assets/icon-{16,32,48,64,128,180,256,512}.png
    assets/aivela.ico  (16, 24, 32, 48, 64, 128, 256)
    clients/windows-app/assets/icon-*.png, icon-48.rgba, aivela.ico
    clients/windows-app/assets/freefall.ico  (legacy packaged name; Aivela mark)

Run from the repository root with the repo venv:
    python scripts/build_brand_icons.py
"""
from __future__ import annotations

import math
import pathlib
import re

from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
CLIENT_ASSETS = ROOT / "clients" / "windows-app" / "assets"

VIEW = 64.0
RX = 10.5
PNG_SIZES = (16, 32, 48, 64, 128, 180, 256, 512)
ICO_SIZES = ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256))

# Brand V3 refreshed gradient: sea-glass jade -> aqua teal -> clear azure.
# Saturated enough to feel lively, kept away from neon.
STOPS = ((0.0, "#42d6b4"), (0.50, "#22aeb4"), (1.0, "#3e82d4"))
DIRECTION = (0.55, 1.0)  # mostly vertical, slightly diagonal
HIGHLIGHT = (0.24, 0.12, 0.20, 0.85)  # cx, cy, strength, radius
SHADE = 0.10


def _hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _mark_path() -> str:
    svg = (ASSETS / "logo.svg").read_text(encoding="utf-8")
    return re.search(r'<path d="([^"]+)"', svg).group(1)


def _polygons(d: str) -> list[list[tuple[float, float]]]:
    subs = []
    for chunk in d.split("Z"):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", chunk)]
        if len(nums) >= 4:
            subs.append([(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)])
    return subs


def write_svg(path: pathlib.Path, d: str) -> None:
    path.write_text(
        f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="0.55" y2="1">
      <stop offset="0" stop-color="#42D6B4"/>
      <stop offset="0.50" stop-color="#22AEB4"/>
      <stop offset="1" stop-color="#3E82D4"/>
    </linearGradient>
    <radialGradient id="hl" cx="0.24" cy="0.12" r="0.85">
      <stop offset="0" stop-color="#ffffff" stop-opacity="0.20"/>
      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="64" height="64" rx="10.5" fill="url(#g)"/>
  <rect width="64" height="64" rx="10.5" fill="url(#hl)"/>
  <path d="{d}" fill="#ffffff" fill-rule="evenodd"/>
</svg>
''',
        encoding="utf-8",
    )


def tile(size: int) -> Image.Image:
    """Rounded-square tile at `size` px with gradient, highlight and the mark."""
    cols = [(t, _hex_rgb(c)) for t, c in STOPS]
    dx, dy = DIRECTION
    norm = math.hypot(dx, dy)
    t_max = (dx + dy) / norm
    img = Image.new("RGB", (size, size))
    pix = img.load()
    hx, hy, hstr, hrad = HIGHLIGHT
    for y in range(size):
        yn = y / (size - 1)
        for x in range(size):
            xn = x / (size - 1)
            t = max(0.0, min(1.0, (xn * dx + yn * dy) / norm / t_max))
            r = g = b = 0.0
            for i in range(len(cols) - 1):
                t0, c0 = cols[i]
                t1, c1 = cols[i + 1]
                if t <= t1 or i == len(cols) - 2:
                    f = 0.0 if t1 == t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
                    r, g, b = (c0[k] + (c1[k] - c0[k]) * f for k in range(3))
                    break
            d = math.hypot(xn - hx, yn - hy) / hrad
            if d < 1.0:
                a = hstr * (1.0 - d) ** 1.6
                r, g, b = (v + (255.0 - v) * a for v in (r, g, b))
            if SHADE > 0 and t > 0.55:
                k = 1.0 - SHADE * ((t - 0.55) / 0.45) ** 2
                r, g, b = r * k, g * k, b * k
            pix[x, y] = (int(round(r)), int(round(g)), int(round(b)))

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=round(RX / VIEW * size), fill=255)
    out = Image.new("RGBA", (size, size))
    out.paste(img, (0, 0), mask)

    # even-odd mark: first subpath is the letter, the rest are its counters
    sup = size * 4
    mark = Image.new("L", (sup, sup), 0)
    dr = ImageDraw.Draw(mark)
    k = sup / VIEW
    for i, poly in enumerate(_polygons(_mark_path())):
        dr.polygon([(px * k, py * k) for px, py in poly], fill=255 if i == 0 else 0)
    mark = mark.resize((size, size), Image.LANCZOS)
    out.paste(Image.new("RGBA", (size, size), (255, 255, 255, 255)), (0, 0), mark)
    return out


def main() -> None:
    d = _mark_path()
    write_svg(ASSETS / "logo.svg", d)
    write_svg(ASSETS / "favicon.svg", d)

    # one supersampled master, then clean downsamples for every size
    master = tile(1024)
    for size in PNG_SIZES:
        im = master.resize((size, size), Image.LANCZOS)
        im.save(ASSETS / f"icon-{size}.png")
        im.save(CLIENT_ASSETS / f"icon-{size}.png")
    im48 = master.resize((48, 48), Image.LANCZOS)
    (CLIENT_ASSETS / "icon-48.rgba").write_bytes(im48.tobytes())

    ico_src = master.resize((256, 256), Image.LANCZOS)
    for dst in (ASSETS / "aivela.ico", CLIENT_ASSETS / "aivela.ico", CLIENT_ASSETS / "freefall.ico"):
        ico_src.save(dst, format="ICO", sizes=list(ICO_SIZES))
    print("brand icons written to", ASSETS, "and", CLIENT_ASSETS)


if __name__ == "__main__":
    main()
