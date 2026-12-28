"""Build an offline interaction study from the production bundles, with no native IPC."""
from pathlib import Path
import html

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "clients/windows-app"


def build():
    template = Path(__file__).with_suffix(".html").read_text("utf8")
    for key, relative in (("FLOATING", "ui-next/dist/floating.html"), ("OVERLAY", "ui/overlay.html")):
        template = template.replace(f"__{key}__", html.escape((APP / relative).read_text("utf8")))
    dest = ROOT / "build/v35/interaction.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(template, encoding="utf8")
    return dest


if __name__ == "__main__":
    print(build())
