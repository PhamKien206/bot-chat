"""Sinh captcha tổng hợp giống captcha sv.tlu.edu.vn (110x35, chữ serif hẹp xanh nhạt, nhiễu xanh đậm)."""
import io
import os
import random

from PIL import Image, ImageDraw, ImageFont, ImageFilter

# Font serif (Times New Roman, Georgia...). Trên Windows: C:/Windows/Fonts; WSL: /mnt/c/Windows/Fonts.
FONT_DIR = os.environ.get("CAPTCHA_FONT_DIR", "/mnt/c/Windows/Fonts").rstrip("/") + "/"
FONTS = ["times.ttf", "timesbd.ttf", "georgia.ttf", "pala.ttf", "cambria.ttc", "sylfaen.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"]
CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
W, H = 110, 35
_cache = {}


def _font(name, size):
    k = (name, size)
    if k not in _cache:
        p = name if name.startswith("/") else FONT_DIR + name
        _cache[k] = ImageFont.truetype(p, size)
    return _cache[k]


def _glyph(ch, rng):
    name = rng.choice(FONTS[:2] * 4 + FONTS)
    size = rng.randint(26, 36)
    f = _font(name, size)
    l, t, r, b = f.getbbox(ch)
    g = Image.new("L", (r - l + 4, b - t + 4), 0)
    ImageDraw.Draw(g).text((2 - l, 2 - t), ch, font=f, fill=255)
    # ép hẹp + kéo cao như mẫu thật
    sx = rng.uniform(0.5, 0.8)
    th = rng.randint(22, 31)
    g = g.resize((max(4, int(g.width * th / g.height * sx)), th), Image.BILINEAR)
    if rng.random() < 0.4:
        g = g.rotate(rng.uniform(-8, 8), resample=Image.BILINEAR, expand=True)
    return g


def make(text=None, rng=random):
    if text is None:
        n = rng.choices([4, 5], [9, 1])[0]
        text = "".join(rng.choice(CHARSET) for _ in range(n))
    bgv = rng.randint(235, 255)
    img = Image.new("RGB", (W, H), (bgv, bgv, bgv))
    d = ImageDraw.Draw(img)
    glyphs = [_glyph(c, rng) for c in text]
    total = sum(g.width for g in glyphs)
    if total > W - 8:
        k = (W - 8) / total
        glyphs = [g.resize((max(3, int(g.width * k)), g.height), Image.BILINEAR) for g in glyphs]
        total = sum(g.width for g in glyphs)
    free = max(0, W - 6 - total)
    gaps = [rng.random() for _ in range(len(glyphs) + 1)]
    s = sum(gaps)
    gaps = [free * gg / s for gg in gaps]
    x = 3 + gaps[0] * rng.uniform(0.3, 1.0)
    base_col = (rng.randint(50, 110), rng.randint(50, 110), rng.randint(190, 240))
    for i, g in enumerate(glyphs):
        y = rng.randint(max(0, (H - g.height) // 2 - 4), max(0, min(H - g.height, (H - g.height) // 2 + 4)))
        col = tuple(max(0, min(255, v + rng.randint(-15, 15))) for v in base_col)
        img.paste(Image.new("RGB", g.size, col), (int(x), y), g)
        x += g.width + gaps[i + 1]
    # đường nhiễu xanh đậm
    for _ in range(rng.randint(4, 11)):
        c = (rng.randint(0, 50), rng.randint(0, 50), rng.randint(100, 220))
        x1, y1 = rng.randint(-30, W - 20), rng.randint(0, H)
        ang_len = rng.randint(30, 130)
        x2, y2 = x1 + ang_len, y1 + rng.randint(-30, 30)
        d.line((x1, y1, x2, y2), fill=c, width=rng.choice([1, 1, 1, 2]))
    # chấm nhiễu
    for _ in range(rng.randint(80, 220)):
        c = (rng.randint(0, 40), rng.randint(0, 40), rng.randint(80, 200))
        px, py = rng.randint(0, W - 1), rng.randint(0, H - 1)
        if rng.random() < 0.3:
            d.rectangle((px, py, px + 1, py), fill=c)
        else:
            d.point((px, py), fill=c)
    if rng.random() < 0.3:
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.2, 0.6)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=rng.randint(55, 95))
    buf.seek(0)
    return Image.open(buf).convert("RGB"), text


if __name__ == "__main__":
    import sys
    out = sys.argv[1]
    imgs = [make()[0].resize((220, 70)) for _ in range(8)]
    sheet = Image.new("RGB", (440, 280), "white")
    for i, im in enumerate(imgs):
        sheet.paste(im, ((i % 2) * 220, (i // 2) * 70))
    sheet.save(out)
