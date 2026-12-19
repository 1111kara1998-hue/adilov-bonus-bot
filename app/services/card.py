"""Брендированная карта пациента с QR-кодом (картинка для бота).

Цвет карты зависит от уровня: бронза, серебро или золото.
"""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from app.config import settings
from app.timeutil import fmt_num

FONTS = Path(__file__).resolve().parent.parent / "web" / "static" / "fonts"
W, H = 1080, 1440

PALETTES = {
    # (верх-слева, низ-справа, блик, акцент текста)
    "bronze": ((214, 146, 102), (70, 34, 16), (255, 214, 182), (255, 232, 214)),
    "silver": ((196, 208, 220), (36, 46, 58), (255, 255, 255), (236, 242, 248)),
    "gold": ((246, 214, 116), (66, 45, 6), (255, 241, 196), (255, 244, 210)),
}
LEVEL_TITLES = {"bronze": "BRONZE", "silver": "SILVER", "gold": "GOLD"}
INK = (12, 31, 38)
TEAL = (15, 154, 138)


@lru_cache(maxsize=32)
def font(weight: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"Inter-{weight}.otf"), size)


def _gradient(c1, c2) -> Image.Image:
    """Диагональный градиент: считаем маленький и растягиваем — быстро и гладко."""
    small = Image.new("RGB", (64, 64))
    px = small.load()
    for y in range(64):
        for x in range(64):
            t = (x + y * 1.3) / (63 * 2.3)
            px[x, y] = tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))
    return small.resize((W, H), Image.BICUBIC)


def _glow(img: Image.Image, center, radius, color, alpha) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = center
    d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(*color, alpha))
    layer = layer.filter(ImageFilter.GaussianBlur(radius // 2))
    img.alpha_composite(layer)


def _tooth(d: ImageDraw.ImageDraw, x: int, y: int, s: float, color) -> None:
    """Простой силуэт зуба (логотип)."""
    pts = [(7, 3), (3, 7.6), (4.6, 13.2), (5.9, 19.5), (7.7, 19.9), (10, 15.5), (14, 15.5),
           (16.3, 19.9), (18.1, 19.5), (19.4, 13.2), (21, 7.6), (17, 3), (12, 4.2)]
    d.polygon([(x + px * s, y + py * s) for px, py in pts], fill=color)


def render_card(
    *, name: str, level: str, balance: int, token: str, short_code: str,
    next_level: tuple[str, int] | None = None,
) -> bytes:
    c1, c2, shine, soft = PALETTES.get(level, PALETTES["bronze"])
    img = _gradient(c1, c2).convert("RGBA")
    _glow(img, (W - 120, 140), 420, shine, 110)
    _glow(img, (80, H - 200), 360, (0, 0, 0), 70)

    # тонкие диагональные линии — «текстура» пластиковой карты
    lines = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(lines)
    for i in range(-H, W, 26):
        ld.line([(i, 0), (i + H * 0.6, H)], fill=(255, 255, 255, 14), width=3)
    mask = Image.linear_gradient("L").rotate(35, expand=False).resize(img.size)
    img.paste(Image.alpha_composite(img, lines), (0, 0), mask)

    d = ImageDraw.Draw(img)
    pad = 80

    # шапка: логотип + уровень
    d.rounded_rectangle((pad, 80, pad + 78, 158), radius=24, fill=(255, 255, 255, 235))
    _tooth(d, pad + 12, 92, 2.25, TEAL)
    d.text((pad + 104, 88), settings.clinic_name.upper(), font=font("Bold", 34), fill=(255, 255, 255))
    d.text((pad + 104, 130), "BONUS CLUB", font=font("SemiBold", 22), fill=(*soft, 220))
    title = LEVEL_TITLES.get(level, level.upper())
    tf = font("ExtraBold", 26)
    spaced = " ".join(title)
    tw = d.textlength(spaced, font=tf) + 56
    pill = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle((W - pad - tw, 92, W - pad, 150), radius=29,
                                           fill=(255, 255, 255, 46), outline=(255, 255, 255, 140), width=2)
    img.alpha_composite(pill)
    d = ImageDraw.Draw(img)
    d.text((W - pad - tw + 28, 106), spaced, font=tf, fill=(255, 255, 255))

    # баланс
    d.text((pad, 226), "БАЛАНС", font=font("SemiBold", 26), fill=(*soft, 210))
    bal = fmt_num(balance)
    bf = font("ExtraBold", 132)
    d.text((pad - 4, 256), bal, font=bf, fill=(255, 255, 255))
    d.text((pad + d.textlength(bal, font=bf) + 18, 352), "бонусов", font=font("Medium", 40), fill=(*soft, 230))

    # прогресс до следующего уровня
    if next_level:
        lvl, need = next_level
        d.text((pad, 446), f"До {LEVEL_TITLES[lvl].title()}: {fmt_num(need)} бонусов",
               font=font("Medium", 28), fill=(*soft, 230))

    # белая панель с QR
    top = 520
    panel = (pad, top, W - pad, H - 150)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((panel[0] + 10, panel[1] + 30, panel[2] - 10, panel[3] + 30),
                                             radius=56, fill=(0, 0, 0, 90))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(28)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(panel, radius=56, fill=(255, 255, 255))

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0, box_size=10)
    qr.add_data(token)
    qr.make(fit=True)
    qimg = qr.make_image(fill_color=INK, back_color="white").convert("RGBA")
    qsize = 460
    qimg = qimg.resize((qsize, qsize), Image.NEAREST)
    qx = (W - qsize) // 2
    qy = top + 66
    img.alpha_composite(qimg, (qx, qy))
    # уголки-видоискатель вокруг QR
    d = ImageDraw.Draw(img)
    m, L_, t = 26, 60, 8
    for cx, cy, sx, sy in [(qx - m, qy - m, 1, 1), (qx + qsize + m, qy - m, -1, 1),
                           (qx - m, qy + qsize + m, 1, -1), (qx + qsize + m, qy + qsize + m, -1, -1)]:
        d.line([(cx, cy), (cx + sx * L_, cy)], fill=TEAL, width=t)
        d.line([(cx, cy), (cx, cy + sy * L_)], fill=TEAL, width=t)

    # имя и код
    y = qy + qsize + 50
    nf = font("Bold", 40)
    d.text(((W - d.textlength(name, font=nf)) / 2, y), name, font=nf, fill=INK)
    code = f"{short_code[:3]}  {short_code[3:]}"
    cf = font("ExtraBold", 64)
    d.text(((W - d.textlength(code, font=cf)) / 2, y + 62), code, font=cf, fill=TEAL)

    # подвал
    foot = "Покажите администратору  ·  код действует 10 минут"
    ff = font("Medium", 28)
    d.text(((W - d.textlength(foot, font=ff)) / 2, H - 112), foot, font=ff, fill=(255, 255, 255, 235))

    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()
