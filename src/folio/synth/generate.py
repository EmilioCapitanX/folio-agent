"""Synthetic phone-screenshot generator with exact ground truth.

Renders fictional broker / crypto / bank app screens (fictional brands, no real UIs) with randomized
layout, theme, language, number format and cut-off lists, so extraction can be evaluated without any
real financial data.

    python -m folio.synth.generate --out data/synth --n 60 --seed 7
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..numbers import LOCALES, format_money, format_number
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
    ("WALMEX", "Walmart de México", 50, 70), ("FEMSAUBD", "FEMSA UBD", 130, 200), ("GFNORTEO", "Banorte", 120, 190),
]
CRYPTO = [
    ("BTC", "Bitcoin", 60000, 120000), ("ETH", "Ethereum", 2000, 5000), ("SOL", "Solana", 90, 300),
    ("USDC", "USD Coin", 1, 1), ("XRP", "XRP", 1, 4), ("ADA", "Cardano", 0.4, 1.2), ("DOGE", "Dogecoin", 0.1, 0.5),
    ("LINK", "Chainlink", 10, 30), ("AVAX", "Avalanche", 20, 60), ("LTC", "Litecoin", 60, 120),
]
BANK_LINES = {
    "en": ["Checking", "Savings", "Emergency fund", "Term deposit", "Joint account", "Holiday pot", "Rent account", "Salary", "Tax reserve"],
    "es": ["Cuenta corriente", "Ahorro", "Fondo de emergencia", "Depósito a plazo", "Cuenta conjunta", "Vacaciones", "Cuenta nómina", "Alquiler", "Reserva fiscal"],
    "fr": ["Compte courant", "Épargne", "Fonds d'urgence", "Dépôt à terme", "Compte joint", "Vacances", "Salaire", "Loyer", "Réserve impôts"],
}
FX = {"USD": 1.0, "EUR": 0.9, "MXN": 18.0}
CURRENCIES = {"en_US": ["USD", "EUR", "MXN"], "es_MX": ["MXN", "USD"], "es_ES": ["EUR"], "fr_FR": ["EUR"]}

_REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
_BOLD = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for p in (_BOLD if bold else _REG):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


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
    for s in specs:
        p: Position = s["pos"]
        change = round(rng.uniform(-4.5, 4.5), 2)  # distractor: must NOT be extracted as a value
        s["change_up"] = change >= 0
        s["change_str"] = ("+" if change >= 0 else "") + format_number(change, 2, locale) + " %"
        s["value_str"] = format_money(p.value, currency, locale)
        s["qty_str"] = format_number(p.quantity, s["qty_dec"], locale) if p.quantity is not None else ""
        s["price_plain"] = format_number(p.price, s["price_dec"], locale) if p.price is not None else ""
        s["price_money"] = format_money(p.price, currency, locale, s["price_dec"]) if p.price is not None else ""
    return specs


# ----------------------------------------------------------------------------- rendering

def _render(specs, *, kind, layout, theme, locale, currency, brand, color, total_str, total_change) -> Image.Image:
    th, tx = THEMES[theme], I18N[locale[:2]]
    img = Image.new("RGB", (W, H), th["bg"])
    d = ImageDraw.Draw(img)
    F = _font

    d.text((36, 22), "9:41", font=F(24, True), fill=th["text"])
    d.rounded_rectangle((W - 96, 24, W - 40, 44), radius=6, outline=th["muted"], width=2)
    d.rectangle((W - 92, 28, W - 64, 40), fill=th["muted"])

    d.ellipse((36, 64, 92, 120), fill=color)
    d.text((64, 92), brand[0], font=F(30, True), fill="#FFFFFF", anchor="mm")
    d.text((108, 92), brand, font=F(32, True), fill=th["text"], anchor="lm")

    d.rounded_rectangle((24, 160, W - 24, 440), radius=28, fill=th["card"])
    d.text((52, 200), tx["total"], font=F(26), fill=th["muted"], anchor="lm")
    d.text((52, 276), total_str, font=F(60, True), fill=th["text"], anchor="lm")
    up = total_change >= 0
    d.text((52, 360), ("▲ " if up else "▼ ") + ("+" if up else "") + format_number(total_change, 2, locale) + " %",
           font=F(26, True), fill=th["up" if up else "down"], anchor="lm")
    d.text((36, 500), tx["holdings"], font=F(32, True), fill=th["text"], anchor="lm")

    first, rh = FIRST_ROW[layout], ROW_H[layout]
    if layout == "table":
        hdr = F(22)
        d.text((36, 588), tx["asset"], font=hdr, fill=th["muted"], anchor="lm")
        if kind != "bank":
            d.text((330, 588), tx["qty"], font=hdr, fill=th["muted"], anchor="rm")
            d.text((520, 588), f"{tx['price']} ({currency})", font=hdr, fill=th["muted"], anchor="rm")
        d.text((684, 588), tx["value"], font=hdr, fill=th["muted"], anchor="rm")

    for i, s in enumerate(specs):
        y = first + i * rh
        if y >= NAV_TOP:
            break
        p: Position = s["pos"]
        chg_col = th["up" if s["change_up"] else "down"]
        if layout == "list":
            sub = f"{p.ticker} · {s['qty_str']}" if p.ticker else f"•••• {s['last4']}"
            d.text((36, y + 18), _fit(d, p.name, F(30, True), 380), font=F(30, True), fill=th["text"])
            d.text((36, y + 60), sub, font=F(24), fill=th["muted"])
            d.text((W - 36, y + 18), s["value_str"], font=F(30, True), fill=th["text"], anchor="ra")
            d.text((W - 36, y + 60), s["change_str"], font=F(24), fill=chg_col, anchor="ra")
            d.line((36, y + rh - 1, W - 36, y + rh - 1), fill=th["line"], width=1)
        elif layout == "cards":
            d.rounded_rectangle((24, y, W - 24, y + 138), radius=20, fill=th["card"])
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
    return img


# ----------------------------------------------------------------------------- one example

def generate_one(rng: random.Random, idx: int, out_dir: Path) -> dict:
    kind = rng.choices(["broker", "crypto", "bank"], [0.45, 0.30, 0.25])[0]
    locale = rng.choice(list(LOCALES))
    currency = rng.choice(CURRENCIES[locale])
    layout = rng.choice(["list", "cards"] if kind == "bank" else ["list", "cards", "table"])
    theme = rng.choice(list(THEMES))
    brand, color = rng.choice(APPS[kind])

    first, rh = FIRST_ROW[layout], ROW_H[layout]
    capacity = (NAV_TOP - first) // rh
    remainder = (NAV_TOP - first) - capacity * rh
    partial = rng.random() < 0.20
    n = capacity + rng.randint(1, 3) if partial else rng.randint(2, capacity)
    pool = {"bank": len(BANK_LINES[locale[:2]]), "broker": len(STOCKS), "crypto": len(CRYPTO)}[kind]
    n = min(n, pool)  # every pool is larger than any layout's capacity, so partial lists stay partial
    specs = _build_specs(rng, kind, n, currency, locale)

    all_values = [s["pos"].value for s in specs]
    total = round(sum(all_values), 2)
    hide_total = rng.random() < 0.10
    total_str = "••••••" if hide_total else format_money(total, currency, locale)
    img = _render(specs, kind=kind, layout=layout, theme=theme, locale=locale, currency=currency, brand=brand,
                  color=color, total_str=total_str, total_change=round(rng.uniform(-3, 3), 2))

    visible = [s["pos"] for s in specs[:capacity]] if partial else [s["pos"] for s in specs]
    ambiguous = []
    if partial and remainder >= 10 and len(specs) > capacity:
        ambiguous = [_key(specs[capacity]["pos"])]  # row cut by the nav bar: extracting it is tolerated, not required

    truth = Snapshot(account_name=brand, currency=currency, displayed_total=None if hide_total else total,
                     positions=visible, is_partial=partial, needs_review=partial,
                     review_reasons=["list cut off"] if partial else [])
    rel = f"images/img_{idx:04d}.png"
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    img.save(out_dir / rel, optimize=False)
    meta = dict(kind=kind, locale=locale, layout=layout, theme=theme, partial=partial, hidden_total=hide_total,
                currency=currency, ambiguous=ambiguous, n_positions_total=n, capacity=capacity)
    return dict(id=f"img_{idx:04d}", image=rel, truth=truth.model_dump(), meta=meta)


def generate_dataset(out_dir: str | Path, n: int = 60, seed: int = 7) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "labels.jsonl", "w", encoding="utf-8") as fh:
        for i in range(1, n + 1):
            rng = random.Random(seed * 100003 + i)
            fh.write(json.dumps(generate_one(rng, i, out), ensure_ascii=False) + "\n")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="data/synth")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    generate_dataset(a.out, a.n, a.seed)
    print(f"wrote {a.n} screenshots + labels.jsonl to {a.out}")


if __name__ == "__main__":
    main()
