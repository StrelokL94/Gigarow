"""Draws the Gigarow icon (assets/icon.png, .ico and Store tiles). Run: python tools/make_icon.py"""
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "assets")


def draw(size=1024):
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    # rounded tile with a diagonal gradient
    grad = Image.new("RGBA", (s, s))
    gd = ImageDraw.Draw(grad)
    a, b = (20, 52, 140), (46, 116, 230)
    for i in range(s * 2):
        t = i / (s * 2)
        c = tuple(int(a[k] + (b[k] - a[k]) * t) for k in range(3)) + (255,)
        gd.line([(i, 0), (0, i)], fill=c, width=2)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.22), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    # faint spreadsheet grid
    for i in range(1, 6):
        x = int(s * i / 6)
        d.line([(x, int(s * 0.08)), (x, int(s * 0.92))], fill=(255, 255, 255, 28), width=max(1, s // 256))
        d.line([(int(s * 0.08), x), (int(s * 0.92), x)], fill=(255, 255, 255, 28), width=max(1, s // 256))
    # a highlighted row across the tile (the "row" in Gigarow)
    d.rounded_rectangle([int(s * 0.12), int(s * 0.70), int(s * 0.88), int(s * 0.80)], radius=int(s * 0.05),
                        fill=(120, 200, 255, 170))
    # big G
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", int(s * 0.60))
    box = d.textbbox((0, 0), "G", font=font)
    gx = (s - (box[2] - box[0])) // 2 - box[0]
    gy = int(s * 0.42) - (box[3] - box[1]) // 2 - box[1]
    shadow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((gx + s * 0.012, gy + s * 0.02), "G", font=font, fill=(0, 0, 40, 120))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(s * 0.012)))
    ImageDraw.Draw(img).text((gx, gy), "G", font=font, fill=(255, 255, 255, 255))
    return img


if __name__ == "__main__":
    big = draw(1024)
    big.resize((512, 512), Image.LANCZOS).save(os.path.join(OUT, "icon.png"))
    big.save(os.path.join(OUT, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    for n in (44, 150, 310):
        big.resize((n, n), Image.LANCZOS).save(os.path.join(OUT, f"icon_{n}.png"))
    print("icons written")
