"""Synthetic phone-screenshot generator with exact ground truth.

Renders fictional broker / crypto / bank app screens (fictional brands, no real UIs) with randomized
layout, theme, language, number format and cut-off lists, so extraction can be evaluated without any
real financial data.

    python -m folio.synth.generate --out data/synth --n 60 --seed 7
    python -m folio.synth.generate --out data/synth_hard --n 60 --seed 9 --difficulty hard
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..numbers import LOCALES, SYMBOLS, format_money, format_number
from ..schema import Position, Snapshot

W, H = 720, 1560
NAV_TOP = H - 130
FIRST_ROW = {"list": 560, "cards": 560, "table": 620}
ROW_H = {"list": 104, "cards": 150, "table": 84}

THEMES = {
    "light": dict(bg="#F7F8FA", card="#FFFFFF", text="#111827", muted="#6B7280", up="#16A34A", down="#DC2626", line="#E5E7EB"),
    "dark": dict(bg="#0B0F19", card="#151B2B", text="#F3F4F6", muted="#9CA3AF", up="#34D399", down="#F87171", line="#263046"),
}
I18N = {
    "en": dict(total="Total balance", holdings="Holdings", asset="Asset", qty="Qty", price="Price", value="Value",
               nav=["Home", "Markets", "Wallet", "Accounts"]),
    "es": dict(total="Saldo total", holdings="Posiciones", asset="Activo", qty="Cant.", price="Precio", value="Valor",
               nav=["Inicio", "Mercado", "Cartera", "Cuentas"]),
    "fr": dict(total="Solde total", holdings="Positions", asset="Actif", qty="Qté", price="Prix", value="Valeur",
               nav=["Accueil", "Marchés", "Portefeuille", "Comptes"]),
}
APPS = {
    "broker": [("Northwind Invest", "#1F6FEB"), ("Cielo Bolsa", "#0E9F6E"), ("Lumen Trade", "#7C3AED")],
    "crypto": [("Quetzal Wallet", "#F59E0B"), ("Coinvela", "#EF4444")],
    "bank": [("Banco Aurora", "#0891B2"), ("Nordlicht Bank", "#334155")],
}
STOCKS = [
    ("AAPL", "Apple Inc.", 170, 260), ("MSFT", "Microsoft Corp.", 380, 480), ("NVDA", "NVIDIA Corp.", 90, 180),
    ("AMZN", "Amazon.com Inc.", 160, 230), ("TSLA", "Tesla Inc.", 180, 420), ("GOOGL", "Alphabet Inc. A", 140, 210),
    ("BRK.B", "Berkshire Hathaway B", 400, 520), ("VOO", "Vanguard S&P 500 ETF", 380, 560),
    ("VT", "Vanguard Total World ETF", 90, 130), ("IWDA", "iShares Core MSCI World", 80, 110),
    # price ranges are in USD and converted with FX. Mexican listings were once given in peso levels (50-200)
    # and then treated as USD, so the model rightly flagged "FEMSA at 150 EUR" as implausible
    ("WALMEX", "Walmart de México", 2.8, 3.9), ("FEMSAUBD", "FEMSA UBD", 7.2, 11.1), ("GFNORTEO", "Banorte", 6.7, 10.6),
]
CRYPTO = [
    ("BTC", "Bitcoin", 60000, 120000), ("ETH", "Ethereum", 2000, 5000), ("SOL", "Solana", 90, 300),
    ("USDC", "USD Coin", 1, 1), ("XRP", "XRP", 1, 4), ("ADA", "Cardano", 0.4, 1.2), ("DOGE", "Dogecoin", 0.1, 0.5),
    ("LINK", "Chainlink", 10, 30), ("AVAX", "Avalanche", 20, 60), ("LTC", "Litecoin", 60, 120),
    ("DOT", "Polkadot", 4, 10), ("ATOM", "Cosmos", 4, 12),
]
BANK_LINES = {
    "en": ["Checking", "Savings", "Emergency fund", "Term deposit", "Joint account", "Holiday pot", "Rent account", "Salary",
           "Tax reserve", "Car fund", "Gifts", "House deposit"],
    "es": ["Cuenta corriente", "Ahorro", "Fondo de emergencia", "Depósito a plazo", "Cuenta conjunta", "Vacaciones",
           "Cuenta nómina", "Alquiler", "Reserva fiscal", "Fondo coche", "Regalos", "Entrada casa"],
    "fr": ["Compte courant", "Épargne", "Fonds d'urgence", "Dépôt à terme", "Compte joint", "Vacances", "Salaire", "Loyer",
           "Réserve impôts", "Fonds voiture", "Cadeaux", "Apport maison"],
}
FX = {"USD": 1.0, "EUR": 0.9, "MXN": 18.0}
CURRENCIES = {"en_US": ["USD", "EUR", "MXN"], "es_MX": ["MXN", "USD"], "es_ES": ["EUR"], "fr_FR": ["EUR"]}

# Linux (CI), Windows, macOS. Pillow's built-in fallback font has no '€', '•', '×' or '…' and draws them as
# boxes, which silently corrupted screenshots on Windows, so a missing font is an error, not a fallback.
_REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf"]
_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
         "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf"]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for p in (_BOLD if bold else _REG):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    raise RuntimeError(f"no usable font found; tried {_BOLD if bold else _REG}. Install DejaVu Sans or Arial.")


def _fit(d: ImageDraw.ImageDraw, text: str, fnt, max_w: float) -> str:
    if d.textlength(text, font=fnt) <= max_w:
        return text
    while text and d.textlength(text + "…", font=fnt) > max_w:
        text = text[:-1]
    return text + "…"


def _key(p: Position) -> str:
    return p.ticker or p.name


# ----------------------------------------------------------------------------- spec building

def _build_specs(rng: random.Random, kind: str, n: int, currency: str, locale: str) -> list[dict]:
    fx = FX[currency]
    lang = locale[:2]
    specs: list[dict] = []
    if kind == "bank":
        names = rng.sample(BANK_LINES[lang], n)
        for nm in names:
            value = round(rng.uniform(150, 25000) * fx, 2)
            specs.append(dict(pos=Position(name=nm, value=value), qty_dec=0, price_dec=2, last4=rng.randint(1000, 9999)))
    else:
        universe = STOCKS if kind == "broker" else CRYPTO
        for tk, nm, lo, hi in rng.sample(universe, n):
            price_dec = 4 if hi < 5 else 2
            price = round(rng.uniform(lo, hi) * fx, price_dec)
            qty_dec = rng.choice([0, 2, 4]) if kind == "broker" else rng.choice([6, 8])
            qty = rng.uniform(150, 15000) * fx / price
            qty = max(1, round(qty)) if qty_dec == 0 else (round(qty, qty_dec) or 10 ** -qty_dec)
            specs.append(dict(
                pos=Position(name=nm, ticker=tk, quantity=float(qty), price=price, value=round(qty * price, 2)),
                qty_dec=qty_dec, price_dec=price_dec, last4=0,
            ))
    return dress_specs(specs, rng, currency, locale)


def dress_specs(specs: list[dict], rng: random.Random, currency: str, locale: str) -> list[dict]:
    """Add the display strings each row needs: value, quantity, price and a distractor change %."""
    for s in specs:
        p: Position = s["pos"]
        change = round(rng.uniform(-4.5, 4.5), 2)  # distractor: must NOT be extracted as a value
        s["change"] = change
        s["change_up"] = change >= 0
        s["change_str"] = ("+" if change >= 0 else "") + format_number(change, 2, locale) + " %"
        s["value_str"] = format_money(p.value, currency, locale)
        s["qty_str"] = format_number(p.quantity, s["qty_dec"], locale) if p.quantity is not None else ""
        s["price_plain"] = format_number(p.price, s["price_dec"], locale) if p.price is not None else ""
        s["price_money"] = format_money(p.price, currency, locale, s["price_dec"]) if p.price is not None else ""
    return specs


# ----------------------------------------------------------------------------- hard mode
# "hard" adds what makes real apps harder to read, on top of the easy generator (whose output is unchanged):
# varied design (header style, font, corner radius, accent colour, total label), decoy money amounts (today's P/L,
# amount invested, per-row P/L in money, promo banners with an amount), notification pop-ups over the header,
# and lossy, downscaled images. Ground truth stays exact: decoys are never balances or positions.

PROMO_H = 112
HARD_FONTS = [  # (regular, bold); whichever pairs exist on this machine are used
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf"),
    ("C:/Windows/Fonts/verdana.ttf", "C:/Windows/Fonts/verdanab.ttf"),
    ("C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/tahomabd.ttf"),
    ("C:/Windows/Fonts/georgia.ttf", "C:/Windows/Fonts/georgiab.ttf"),
    ("C:/Windows/Fonts/calibri.ttf", "C:/Windows/Fonts/calibrib.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Verdana.ttf", "/System/Library/Fonts/Supplemental/Verdana Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Georgia.ttf", "/System/Library/Fonts/Supplemental/Georgia Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Tahoma.ttf", "/System/Library/Fonts/Supplemental/Tahoma Bold.ttf"),
]
TOTAL_LABELS = {
    "en": ["Total balance", "Portfolio value", "Net worth", "Your assets"],
    "es": ["Saldo total", "Valor de la cartera", "Patrimonio", "Tus activos"],
    "fr": ["Solde total", "Valeur du portefeuille", "Patrimoine", "Vos avoirs"],
}
HARD_TEXT = {
    "en": dict(invested="Invested", today="today", promos=["Invite a friend and get {amt}", "Deposit {amt} or more, get a bonus", "Earn 4.5% APY on idle cash"],
               notes=[("Messages", "Are we still on for dinner?"), ("Calendar", "Dentist in 30 minutes"), ("Mail", "Your statement is ready")]),
    "es": dict(invested="Invertido", today="hoy", promos=["Invita a un amigo y gana {amt}", "Deposita {amt} o más y llévate un bono", "Gana 4.5% anual en tu efectivo"],
               notes=[("Mensajes", "¿Seguimos con la cena?"), ("Calendario", "Dentista en 30 minutos"), ("Correo", "Tu estado de cuenta está listo")]),
    "fr": dict(invested="Investi", today="aujourd'hui", promos=["Parrainez un ami et gagnez {amt}", "Déposez {amt} ou plus, recevez un bonus", "Gagnez 4,5 % par an sur vos liquidités"],
               notes=[("Messages", "On dîne toujours ensemble ?"), ("Calendrier", "Dentiste dans 30 minutes"), ("Mail", "Votre relevé est disponible")]),
}


# every character the generator draws that a font might lack. A missing one renders as a box (seen with Georgia's
# narrow no-break space and Georgia/Verdana's arrows), which silently corrupts the screenshot
REQUIRED_GLYPHS = "€$•×…·@%\u202f\u00a0áéíóúñçüÉà"  # hard mode draws ▲/▼ as shapes, so fonts need not have them


def missing_glyphs(font: ImageFont.FreeTypeFont, chars: str = REQUIRED_GLYPHS) -> list[str]:
    def draw(ch: str) -> bytes:
        im = Image.new("L", (80, 80))
        ImageDraw.Draw(im).text((5, 5), ch, font=font, fill=255)
        return im.tobytes()
    notdef = draw("\U000F0000")  # a private-use code point no font covers
    return [c for c in chars if draw(c) == notdef]


_FONT_CACHE: list[tuple[str, str]] | None = None


def _available_fonts() -> list[tuple[str, str]]:
    global _FONT_CACHE
    if _FONT_CACHE is None:
        _FONT_CACHE = [f for f in HARD_FONTS if Path(f[0]).exists() and Path(f[1]).exists()
                       and not missing_glyphs(ImageFont.truetype(f[0], 30)) and not missing_glyphs(ImageFont.truetype(f[1], 30))]
    return _FONT_CACHE


def _family_font(family: tuple[str, str]):
    return lambda size, bold=False: ImageFont.truetype(family[1 if bold else 0], size)


def _hsl_hex(h: float, s: float, l: float) -> str:
    import colorsys
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))


def _draw_style(srng: random.Random, locale: str, currency: str) -> dict:
    lang = locale[:2]
    fonts = _available_fonts()
    font = fonts[int(srng.random() * len(fonts))] if fonts else None  # one draw whatever the font count
    promo = srng.choice(HARD_TEXT[lang]["promos"]) if srng.random() < 0.4 else None
    if promo:
        promo = promo.format(amt=format_money(srng.choice([10, 20, 50, 100]) * FX[currency], currency, locale, 0))
    return dict(
        header=srng.choice(["card", "banner", "plain"]),
        font=font,
        radius=srng.choice([0, 8, 16, 28, 36]),
        accent=_hsl_hex(srng.random(), srng.uniform(0.45, 0.8), srng.uniform(0.35, 0.5)),
        total_label=srng.choice(TOTAL_LABELS[lang]),
        secondary=srng.random() < 0.6,
        promo=promo,
        row_money=srng.random() < 0.5,
        list_price=srng.random() < 0.5,
        notification=srng.choice(HARD_TEXT[lang]["notes"]) if srng.random() < 0.25 else None,
        degrade=(round(srng.uniform(0.6, 0.85), 2), srng.randint(45, 80)) if srng.random() < 0.5 else None,
        invested_ratio=srng.uniform(0.7, 1.25),
    )


def _signed_money(v: float, currency: str, locale: str) -> str:
    return ("+" if v >= 0 else "") + format_money(v, currency, locale)


class OverlapError(AssertionError):
    """Raised when a hard-mode screenshot would contain overlapping text (it is never saved)."""


def _overlaps(a, b, pad: int = 6) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _draw_hard_row(d, F, th, layout, y, s, p, chg_col) -> None:
    """Hard-mode row. Fixed texts are placed first; amounts shrink (down to 14 px) until they clear their
    neighbours, as real apps do with long numbers. Anything that still collides raises OverlapError, so an
    unreadable screenshot is never written with a label that claims the text is readable."""
    placed: list[tuple] = []

    def put(xy, text, size, bold=False, fill=None, anchor="la", shrink=False, max_w=None):
        if max_w is not None:
            text = _fit(d, text, F(size, bold), max_w)
        while True:
            box = d.textbbox(xy, text, font=F(size, bold), anchor=anchor)
            if not any(_overlaps(box, q) for q in placed):
                break
            if not shrink or size <= 14:
                raise OverlapError(f"text {text!r} overlaps a neighbour")
            size -= 1
        d.text(xy, text, font=F(size, bold), fill=fill, anchor=anchor)
        placed.append(box)

    if layout == "list":
        if not p.ticker:
            sub = f"•••• {s['last4']}"
        elif s.get("show_price"):
            sub = f"{p.ticker} · {s['qty_str']} @ {s['price_money']}"
        else:
            sub = f"{p.ticker} · {s['qty_str']}"
        put((36, y + 18), p.name, 30, True, th["text"], max_w=380)
        put((36, y + 60), sub, 24, False, th["muted"])
        put((W - 36, y + 18), s["value_str"], 30, True, th["text"], "ra", shrink=True)
        put((W - 36, y + 60), s["change_str"], 24, False, chg_col, "ra", shrink=True)
        d.line((36, y + ROW_H["list"] - 1, W - 36, y + ROW_H["list"] - 1), fill=th["line"], width=1)
    elif layout == "cards":
        title = p.ticker or p.name
        put((48, y + 20), title, 34, True, th["text"], max_w=300)
        put((48, y + 66), p.name if p.ticker else f"•••• {s['last4']}", 22, False, th["muted"], max_w=300)
        if p.ticker:
            put((48, y + 98), f"{s['qty_str']} × {s['price_money']}", 24, False, th["muted"])
        put((W - 48, y + 20), s["value_str"], 34, True, th["text"], "ra", shrink=True)
        put((W - 48, y + 66), s["change_str"], 24, False, chg_col, "ra", shrink=True)
    else:
        title = p.ticker or p.name
        put((36, y + 12), title, 26, True, th["text"], max_w=220)
        put((36, y + 48), p.name if p.ticker else f"•••• {s['last4']}", 18, False, th["muted"], max_w=220)
        if p.ticker:
            put((520, y + 14), s["price_plain"], 22, False, th["text"], "ra", shrink=True)
            put((330, y + 14), s["qty_str"], 22, False, th["text"], "ra", shrink=True)
        put((684, y + 14), s["value_str"], 22, True, th["text"], "ra", shrink=True)
        put((684, y + 48), s["change_str"], 18, False, chg_col, "ra", shrink=True)
        d.line((36, y + ROW_H["table"] - 1, W - 36, y + ROW_H["table"] - 1), fill=th["line"], width=1)


def _degrade(img: Image.Image, factor: float, quality: int) -> Image.Image:
    """Downscale and JPEG-compress, like a screenshot forwarded through a messaging app."""
    import io
    small = img.resize((round(W * factor), round(H * factor)), Image.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=quality)
    buf.seek(0)
    return Image.open(buf).convert("RGB")


# ----------------------------------------------------------------------------- rendering

def _render(specs, *, kind, layout, theme, locale, currency, brand, color, total_str, total_change,
            style: dict | None = None, first: int | None = None, scrolled: bool = False) -> Image.Image:
    st = style or {}
    th, tx = THEMES[theme], I18N[locale[:2]]
    img = Image.new("RGB", (W, H), th["bg"])
    d = ImageDraw.Draw(img)
    F = _family_font(st["font"]) if st.get("font") else _font
    radius = st.get("radius", 28)
    header = st.get("header", "card")

    d.text((36, 22), "9:41", font=F(24, True), fill=th["text"])
    d.rounded_rectangle((W - 96, 24, W - 40, 44), radius=6, outline=th["muted"], width=2)
    d.rectangle((W - 92, 28, W - 64, 40), fill=th["muted"])

    d.ellipse((36, 64, 92, 120), fill=color)
    d.text((64, 92), brand[0], font=F(30, True), fill="#FFFFFF", anchor="mm")
    d.text((108, 92), brand, font=F(32, True), fill=th["text"], anchor="lm")

    if not scrolled:  # a screen scrolled down past the header shows only rows
        # total area: card (easy), full-width colour banner, or plain centred text
        up = total_change >= 0
        label_fill, total_fill, x, anchor = th["muted"], th["text"], 52, "lm"
        if header == "card":
            d.rounded_rectangle((24, 160, W - 24, 440), radius=radius, fill=th["card"])
        elif header == "banner":
            d.rectangle((0, 150, W, 450), fill=st["accent"])
            label_fill, total_fill = "#E5E7EB", "#FFFFFF"
        else:
            x, anchor = W // 2, "mm"
        d.text((x, 200), st.get("total_label", tx["total"]), font=F(26), fill=label_fill, anchor=anchor)
        d.text((x, 276), total_str, font=F(60, True), fill=total_fill, anchor=anchor)
        change = ("▲ " if up else "▼ ") + ("+" if up else "") + format_number(total_change, 2, locale) + " %"
        chg_fill = th["up" if up else "down"] if header != "banner" else "#FFFFFF"
        if not st:
            d.text((x, 360), change, font=F(26, True), fill=chg_fill, anchor=anchor)
        else:
            text = ("+" if up else "") + format_number(total_change, 2, locale) + " %"
            if st.get("secondary"):
                # decoys next to the total: today's P/L in money and the amount invested. Neither is the balance.
                text = (_signed_money(st["pnl_total"], currency, locale)
                        + f" ({'+' if up else ''}{format_number(total_change, 2, locale)} %) " + HARD_TEXT[locale[:2]]["today"])
                d.text((x, 408), f"{HARD_TEXT[locale[:2]]['invested']} {format_money(st['invested'], currency, locale)}",
                       font=F(24), fill=label_fill, anchor=anchor)
            # arrow drawn as a triangle (app icons are shapes, and several fonts lack the glyph)
            width = 30 + d.textlength(text, font=F(26, True))
            x0 = x if anchor == "lm" else x - width / 2
            tri = [(x0, 370), (x0 + 20, 370), (x0 + 10, 352)] if up else [(x0, 352), (x0 + 20, 352), (x0 + 10, 370)]
            d.polygon(tri, fill=chg_fill)
            d.text((x0 + 30, 360), text, font=F(26, True), fill=chg_fill, anchor="lm")

        holdings_y = 500
        if st.get("promo"):
            d.rounded_rectangle((24, 466, W - 24, 466 + PROMO_H - 22), radius=min(radius, 24), fill=st["accent"])
            d.text((52, 466 + (PROMO_H - 22) // 2), _fit(d, st["promo"], F(26, True), W - 110), font=F(26, True),
                   fill="#FFFFFF", anchor="lm")
            holdings_y += PROMO_H
        d.text((36, holdings_y), tx["holdings"], font=F(32, True), fill=th["text"], anchor="lm")

    first = FIRST_ROW[layout] if first is None else first
    rh = ROW_H[layout]
    if layout == "table":
        hdr = F(22)
        hy = first - 32
        d.text((36, hy), tx["asset"], font=hdr, fill=th["muted"], anchor="lm")
        if kind != "bank":
            d.text((330, hy), tx["qty"], font=hdr, fill=th["muted"], anchor="rm")
            d.text((520, hy), f"{tx['price']} ({currency})", font=hdr, fill=th["muted"], anchor="rm")
        d.text((684, hy), tx["value"], font=hdr, fill=th["muted"], anchor="rm")

    for i, s in enumerate(specs):
        y = first + i * rh
        if y >= NAV_TOP:
            break
        p: Position = s["pos"]
        chg_col = th["up" if s["change_up"] else "down"]
        if st:
            if layout == "cards":
                d.rounded_rectangle((24, y, W - 24, y + 138), radius=min(radius, 20), fill=th["card"])
            _draw_hard_row(d, F, th, layout, y, s, p, chg_col)
            continue
        if layout == "list":
            if not p.ticker:
                sub = f"•••• {s['last4']}"
            elif s.get("show_price"):
                sub = f"{p.ticker} · {s['qty_str']} @ {s['price_money']}"
            else:
                sub = f"{p.ticker} · {s['qty_str']}"
            d.text((36, y + 18), _fit(d, p.name, F(30, True), 380), font=F(30, True), fill=th["text"])
            d.text((36, y + 60), sub, font=F(24), fill=th["muted"])
            d.text((W - 36, y + 18), s["value_str"], font=F(30, True), fill=th["text"], anchor="ra")
            d.text((W - 36, y + 60), s["change_str"], font=F(24), fill=chg_col, anchor="ra")
            d.line((36, y + rh - 1, W - 36, y + rh - 1), fill=th["line"], width=1)
        elif layout == "cards":
            d.rounded_rectangle((24, y, W - 24, y + 138), radius=min(radius, 20) if st else 20, fill=th["card"])
            title = p.ticker or p.name
            d.text((48, y + 20), _fit(d, title, F(34, True), 300), font=F(34, True), fill=th["text"])
            d.text((48, y + 66), _fit(d, p.name, F(22), 300) if p.ticker else f"•••• {s['last4']}", font=F(22), fill=th["muted"])
            if p.ticker:
                d.text((48, y + 98), f"{s['qty_str']} × {s['price_money']}", font=F(24), fill=th["muted"])
            d.text((W - 48, y + 20), s["value_str"], font=F(34, True), fill=th["text"], anchor="ra")
            d.text((W - 48, y + 66), s["change_str"], font=F(24), fill=chg_col, anchor="ra")
        else:
            title = p.ticker or p.name
            d.text((36, y + 12), _fit(d, title, F(26, True), 220), font=F(26, True), fill=th["text"])
            d.text((36, y + 48), _fit(d, p.name, F(18), 220) if p.ticker else f"•••• {s['last4']}", font=F(18), fill=th["muted"])
            if p.ticker:
                d.text((330, y + 14), s["qty_str"], font=F(22), fill=th["text"], anchor="ra")
                d.text((520, y + 14), s["price_plain"], font=F(22), fill=th["text"], anchor="ra")
            d.text((684, y + 14), s["value_str"], font=F(22, True), fill=th["text"], anchor="ra")
            d.text((684, y + 48), s["change_str"], font=F(18), fill=chg_col, anchor="ra")
            d.line((36, y + rh - 1, W - 36, y + rh - 1), fill=th["line"], width=1)

    # bottom nav is drawn last so it clips a half-visible row (the realistic scrolled-list case)
    d.rectangle((0, NAV_TOP, W, H), fill=th["card"])
    d.line((0, NAV_TOP, W, NAV_TOP), fill=th["line"], width=2)
    for k, label in enumerate(tx["nav"]):
        d.text((W / 8 * (2 * k + 1), NAV_TOP + 56), label, font=F(22, k == 0), fill=color if k == 0 else th["muted"], anchor="mm")
    d.rounded_rectangle((W / 2 - 70, H - 20, W / 2 + 70, H - 14), radius=3, fill=th["muted"])

    if st.get("notification"):
        # a system notification slides over the status bar and app header (never over the total)
        app, msg = st["notification"]
        bg, fg = ("#F9FAFB", "#111827") if theme == "dark" else ("#1F2937", "#F9FAFB")
        d.rounded_rectangle((16, 12, W - 16, 136), radius=24, fill=bg)
        d.text((40, 48), app, font=F(22, True), fill=fg, anchor="lm")
        d.text((40, 96), _fit(d, msg, F(24), W - 100), font=F(24), fill=fg, anchor="lm")
    if st.get("degrade"):
        img = _degrade(img, *st["degrade"])
    return img


# ----------------------------------------------------------------------------- one example

def generate_one(rng: random.Random, idx: int, out_dir: Path, difficulty: str = "easy") -> dict:
    kind = rng.choices(["broker", "crypto", "bank"], [0.45, 0.30, 0.25])[0]
    locale = rng.choice(list(LOCALES))
    currency = rng.choice(CURRENCIES[locale])
    layout = rng.choice(["list", "cards"] if kind == "bank" else ["list", "cards", "table"])
    theme = rng.choice(list(THEMES))
    brand, color = rng.choice(APPS[kind])

    style = None
    if difficulty == "hard":
        # one draw from the main stream seeds all style choices, so easy output never changes
        srng = random.Random(rng.random())
        style = _draw_style(srng, locale, currency)
        color = style["accent"]

    first, rh = FIRST_ROW[layout] + (PROMO_H if style and style["promo"] else 0), ROW_H[layout]
    capacity = (NAV_TOP - first) // rh
    remainder = (NAV_TOP - first) - capacity * rh
    partial = rng.random() < 0.20
    # a partial list hides at least one whole row beyond the half-visible one. With only one extra row, that row
    # could be fully readable (cards layout), so the screen showed the whole account but was labelled "cut off"
    n = capacity + rng.randint(2, 4) if partial else rng.randint(2, capacity)
    pool = {"bank": len(BANK_LINES[locale[:2]]), "broker": len(STOCKS), "crypto": len(CRYPTO)}[kind]
    n = min(n, pool)
    assert not partial or n >= capacity + 2, "every pool must exceed the largest layout capacity by 2"
    specs = _build_specs(rng, kind, n, currency, locale)

    all_values = [s["pos"].value for s in specs]
    total = round(sum(all_values), 2)
    hide_total = rng.random() < 0.10
    total_str = "••••••" if hide_total else format_money(total, currency, locale)
    total_change = round(rng.uniform(-3, 3), 2)

    if style:
        style["secondary"] = style["secondary"] and not hide_total  # privacy mode masks every amount
        style["pnl_total"] = round(total * total_change / 100, 2)
        style["invested"] = round(total * style["invested_ratio"], 2)
        for s in specs:
            if style["row_money"]:  # per-row P/L as money: a second amount right under the value
                s["change_str"] = _signed_money(round(s["pos"].value * s["change"] / 100, 2), currency, locale)
        if layout == "list" and style["list_price"] and kind != "bank":
            # "qty @ price" on every row or on none: real apps format all rows alike (a mixed screen made one
            # row's lone number look ambiguous). Decided by length, not by measuring in the chosen font, so labels
            # are the same on every OS even though installed fonts differ
            subs = [f"{s['pos'].ticker} · {s['qty_str']} @ {s['price_money']}" for s in specs]
            if all(len(x) <= 28 for x in subs):
                for s in specs:
                    s["show_price"] = True

    img = _render(specs, kind=kind, layout=layout, theme=theme, locale=locale, currency=currency, brand=brand,
                  color=color, total_str=total_str, total_change=total_change, style=style, first=first)

    shown = specs[:capacity] if partial else specs
    visible = [s["pos"] for s in shown]
    if layout == "list":
        # the list layout shows quantity and value but no unit price, unless hard mode printed it ("qty @ price")
        visible = [p if s.get("show_price") else p.model_copy(update={"price": None}) for p, s in zip(visible, shown)]
    ambiguous = []
    if partial and remainder >= 10 and len(specs) > capacity:
        ambiguous = [_key(specs[capacity]["pos"])]  # row cut by the nav bar: extracting it is tolerated, not required

    truth = Snapshot(account_name=brand, currency=currency, currency_symbol=SYMBOLS.get((locale, currency), currency),
                     displayed_total=None if hide_total else total,
                     positions=visible, is_partial=partial, needs_review=partial,
                     review_reasons=["list cut off"] if partial else [])
    rel = f"images/img_{idx:04d}.png"
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    img.save(out_dir / rel, optimize=False)
    meta = dict(kind=kind, locale=locale, layout=layout, theme=theme, partial=partial, hidden_total=hide_total,
                currency=currency, ambiguous=ambiguous, n_positions_total=n, capacity=capacity)
    if style:
        meta.update(difficulty="hard", header=style["header"], font=Path(style["font"][0]).stem if style["font"] else "default",
                    decoy_totals=style["secondary"], promo=bool(style["promo"]), row_detail="money" if style["row_money"] else "pct",
                    list_price=any(s.get("show_price") for s in shown), notification=bool(style["notification"]),
                    degraded=bool(style["degrade"]))
    return dict(id=f"img_{idx:04d}", image=rel, truth=truth.model_dump(), meta=meta)


def generate_dataset(out_dir: str | Path, n: int = 60, seed: int = 7, difficulty: str = "easy") -> Path:
    if difficulty not in ("easy", "hard"):
        raise ValueError(f"difficulty must be 'easy' or 'hard', not {difficulty!r}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "labels.jsonl", "w", encoding="utf-8") as fh:
        for i in range(1, n + 1):
            rng = random.Random(seed * 100003 + i)
            fh.write(json.dumps(generate_one(rng, i, out, difficulty), ensure_ascii=False) + "\n")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="data/synth")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--difficulty", choices=["easy", "hard"], default="easy",
                    help="hard: varied designs, decoy amounts, promos, notifications, lossy images")
    a = ap.parse_args()
    generate_dataset(a.out, a.n, a.seed, a.difficulty)
    print(f"wrote {a.n} {a.difficulty} screenshots + labels.jsonl to {a.out}")


if __name__ == "__main__":
    main()
