"""Build Mox's app icon from the verified listening-state screenshot."""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)

shot = Image.open(ROOT / "docs" / "screenshots" / "mox-listening.png").convert("RGB")
face = shot.crop((70, 60, 430, 420)).resize((256, 256), Image.Resampling.LANCZOS).convert("RGBA")
mask = Image.new("L", (256, 256), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, 255, 255), radius=52, fill=255)
face.putalpha(mask)
draw = ImageDraw.Draw(face)
draw.rounded_rectangle((4, 4, 251, 251), radius=48, outline=(125, 245, 223, 230), width=5)
face.save(ASSETS / "mox.png")
face.save(
    ASSETS / "mox.ico",
    format="ICO",
    sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
)
print(f"Wrote {ASSETS / 'mox.ico'} and {ASSETS / 'mox.png'}")
