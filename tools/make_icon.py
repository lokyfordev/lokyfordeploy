"""Draws the app icon (white LD on an ink rounded square) into lokyfordeploy/assets/icon.ico."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
SIZE = 256

image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
draw = ImageDraw.Draw(image)
draw.rounded_rectangle((8, 8, SIZE - 8, SIZE - 8), radius=56, fill="#0A0A0A")
font = None
for name in ("segoeuib.ttf", "arialbd.ttf"):
    try:
        font = ImageFont.truetype(name, 118)
        break
    except OSError:
        continue
font = font or ImageFont.load_default()
box = draw.textbbox((0, 0), "LD", font=font)
x = (SIZE - (box[2] - box[0])) / 2 - box[0]
y = (SIZE - (box[3] - box[1])) / 2 - box[1]
draw.text((x, y), "LD", font=font, fill="#FFFFFF")
target = ROOT / "lokyfordeploy" / "assets" / "icon.ico"
image.save(target, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print(f"Wrote {target}")
