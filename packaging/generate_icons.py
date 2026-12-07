"""Regenerate tray icon and Windows ICO from the master PNG.

Run from the project root:
    python packaging/generate_icons.py
"""

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SOURCE = ASSETS / "FileOrganizerStealth.png"
TRAY = ASSETS / "tray_icon.png"
ICO = ASSETS / "FileOrganizerStealth.ico"


def square_icon(image: Image.Image, size: int, padding_ratio: float) -> Image.Image:
    bbox = image.getchannel("A").getbbox()
    content = image.crop(bbox)
    padding = round(size * padding_ratio)
    max_dim = size - 2 * padding
    scale = min(max_dim / content.width, max_dim / content.height)
    resized = content.resize(
        (max(1, round(content.width * scale)), max(1, round(content.height * scale))),
        Image.Resampling.LANCZOS,
    )
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.alpha_composite(
        resized,
        ((size - resized.width) // 2, (size - resized.height) // 2),
    )
    return canvas


def main() -> None:
    source = Image.open(SOURCE).convert("RGBA")

    tray = square_icon(source, 256, 10 / 256)
    tray.save(TRAY, optimize=True)

    icon = square_icon(source, 256, 0.06)
    icon.save(
        ICO,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
    )

    print(f"Wrote {TRAY}")
    print(f"Wrote {ICO}")


if __name__ == "__main__":
    main()
