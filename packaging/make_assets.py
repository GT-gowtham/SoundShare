"""Draws the app icon (soundshare.ico) and the Microsoft Store logos from one design."""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GLYPH = "\uE7F6"  # headphones, Segoe Fluent Icons
FONT = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "SegoeIcons.ttf")


def tile(size, radius_frac=0.22, glyph_frac=0.58, rounded=True):
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    grad = Image.new("RGBA", (s, s))
    d = ImageDraw.Draw(grad)
    for y in range(s):  # violet gradient, top to bottom
        t = y / s
        d.line([(0, y), (s, y)], fill=(int(123 - 32 * t), int(108 - 38 * t), int(246 - 26 * t), 255))
    mask = Image.new("L", (s, s), 0)
    r = int(s * radius_frac) if rounded else 0
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=r, fill=255)
    img.paste(grad, (0, 0), mask)
    font = ImageFont.truetype(FONT, int(s * glyph_frac))
    ImageDraw.Draw(img).text((s / 2, s / 2 + s * 0.015), GLYPH, font=font, fill="white", anchor="mm")
    return img.resize((size, size), Image.LANCZOS)


def wide(w, h):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    t = tile(h, glyph_frac=0.5)
    img.paste(t, ((w - h) // 2, 0), t)
    return img


def main():
    tile(256).save(os.path.join(ROOT, "soundshare.ico"),
                   sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    out = os.path.join(ROOT, "packaging", "msix", "Assets")
    os.makedirs(out, exist_ok=True)
    tile(50).save(os.path.join(out, "StoreLogo.png"))
    tile(150).save(os.path.join(out, "Square150x150Logo.png"))
    tile(44, glyph_frac=0.62).save(os.path.join(out, "Square44x44Logo.png"))
    wide(310, 150).save(os.path.join(out, "Wide310x150Logo.png"))
    print("assets written")


if __name__ == "__main__":
    sys.exit(main())
