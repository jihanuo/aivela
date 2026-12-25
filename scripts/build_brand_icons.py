"""Build the Aivela / Aivie brand icon set from the vector A-mark path.

The mark is one vector outline (even-odd A / sail shape) stored in
assets/logo.svg. It is shown bare — no tile or frame behind it — with a
Google-inspired gradient running from blue through violet and red to yellow.
This script writes every export the app and site use:

    assets/logo.svg, assets/favicon.svg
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
PAD = 0.10  # padding around the mark inside the square canvas
PNG_SIZES = (16, 32, 48, 64, 128, 180, 256, 512)
ICO_SIZES = ((16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256))

# Google-inspired AI gradient: Google blue -> periwinkle -> violet -> Google red
# -> Google yellow. The mark stays legible on light and dark backgrounds.
STOPS = (
    (0.00, "#4285f4"),
    (0.30, "#5e8bf7"),
    (0.55, "#9b72cb"),
    (0.78, "#ea4335"),
    (1.00, "#fbbc05"),
)
DIRECTION = (0.55, 1.0)  # mostly vertical, slightly diagonal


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


def _geometry(polys: list[list[tuple[float, float]]]) -> tuple[float, float, float]:
    """Tight square viewBox (x0, y0, side) with PAD around the mark."""
    xs = [p[0] for poly in polys for p in poly]
    ys = [p[1] for poly in polys for p in poly]
    bw, bh = max(xs) - min(xs), max(ys) - min(ys)
    scale = min((1 - 2 * PAD) * VIEW / bw, (1 - 2 * PAD) * VIEW / bh)
    side = VIEW / scale
    x0 = (min(xs) + max(xs)) / 2 - side / 2
    y0 = (min(ys) + max(ys)) / 2 - side / 2
    return x0, y0, side


def _gradient_end(x0: float, y0: float, side: float) -> tuple[float, float]:
    """End point (userSpaceOnUse) so colors span the square from top-left blue
    to bottom-right yellow along DIRECTION."""
    dx, dy = DIRECTION
    lam = side * (dx + dy) / (dx * dx + dy * dy)
    return x0 + lam * dx, y0 + lam * dy


def write_svg(path: pathlib.Path, d: str) -> None:
    x0, y0, side = _geometry(_polygons(d))
    ex, ey = _gradient_end(x0, y0, side)
    stops = "\n".join(f'      <stop offset="{t:g}" stop-color="{c}"/>' for t, c in STOPS)
    path.write_text(
        f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.3f} {y0:.3f} {side:.3f} {side:.3f}" width="64" height="64">
  <defs>
    <linearGradient id="g" gradientUnits="userSpaceOnUse" x1="{x0:.3f}" y1="{y0:.3f}" x2="{ex:.3f}" y2="{ey:.3f}">
{stops}
    </linearGradient>
  </defs>
  <path d="{d}" fill="url(#g)" fill-rule="evenodd"/>
</svg>
''',
        encoding="utf-8",
    )


def mark(size: int) -> Image.Image:
    """Bare gradient A-mark on a transparent square at `size` px."""
    polys = _polygons(_mark_path())
    x0, y0, side = _geometry(polys)
    k = size / side

    sup = size * 4
    mask = Image.new("L", (sup, sup), 0)
    draw = ImageDraw.Draw(mask)
    for i, poly in enumerate(polys):
        draw.polygon([((px - x0) * k * 4, (py - y0) * k * 4) for px, py in poly], fill=255 if i == 0 else 0)
    mask = mask.resize((size, size), Image.LANCZOS)

    cols = [(t, _hex_rgb(c)) for t, c in STOPS]
    dx, dy = DIRECTION
    span = dx + dy
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pix = grad.load()
    for y in range(size):
        yn = y / (size - 1)
        for x in range(size):
            xn = x / (size - 1)
            t = max(0.0, min(1.0, (xn * dx + yn * dy) / span))
            for i in range(len(cols) - 1):
                t0, c0 = cols[i]
                t1, c1 = cols[i + 1]
                if t <= t1 or i == len(cols) - 2:
                    f = 0.0 if t1 == t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
                    r, g, b = (int(round(c0[j] + (c1[j] - c0[j]) * f)) for j in range(3))
                    break
            pix[x, y] = (r, g, b, 255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    return out


def main() -> None:
    d = _mark_path()
    write_svg(ASSETS / "logo.svg", d)
    write_svg(ASSETS / "favicon.svg", d)

    # one supersampled master, then clean downsamples for every size
    master = mark(1024)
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
