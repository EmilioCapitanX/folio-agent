"""Demo mode: try the agent with no API key and no screenshots of your own.

Draws a few fictional app screenshots on this machine and pairs each with a scripted reading, so the MCP server
can run the whole workflow (import, checks, approval, totals) without calling Claude to read the images. The
reading step is what the evals measure; the demo skips it and says so.

    FOLIO_DEMO=1 python -m folio.mcp_server   # first start creates round 1 in ~/.folio-demo
    python -m folio.demo next                 # round 2: updates, one misread, one wrong-account screenshot
    python -m folio.demo reset                # start over

Round 1: three accounts, one of them a list scrolled over two screenshots. Round 2: a clean update, a scripted
misread (a dropped digit) that the checks must catch, and another bank's screenshot filed under the wrong account.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
from pathlib import Path
from typing import Optional

from .extractors.base import ExtractionResult
from .numbers import SYMBOLS, format_money
from .schema import AccountContext, Position, Snapshot
from .store import Store
from .synth.generate import FIRST_ROW, dress_specs, _render

MARKER = "FOLIO_DEMO"          # only a folder holding this file is ever reset
READINGS = "readings.json"
ACCOUNTS = [("Northwind Invest", "USD"), ("Quetzal Wallet", "EUR"), ("Banco Aurora", "MXN")]
INSTRUCTIONS = (
    "\n\nDEMO MODE: the accounts and screenshots are fictional and the readings are scripted (no image is sent to "
    "Claude), so the workflow can be tried without an API key. Say so once if the user seems unaware. When round 1 "
    "is done, the user can run `python -m folio.demo next` for round 2.")


def demo_home() -> Path:
    return Path(os.environ.get("FOLIO_DEMO_HOME") or Path.home() / ".folio-demo")


def _stock(ticker: str, name: str, qty: float, price: float, qty_dec: int = 0) -> dict:
    return dict(pos=Position(name=name, ticker=ticker, quantity=qty, price=price, value=round(qty * price, 2)),
                qty_dec=qty_dec, price_dec=2, last4=0)


def _bank(name: str, value: float, last4: int) -> dict:
    return dict(pos=Position(name=name, value=value), qty_dec=0, price_dec=2, last4=last4)


def _northwind(prices: list[float]) -> list[dict]:
    held = [("AAPL", "Apple Inc.", 12), ("MSFT", "Microsoft Corp.", 6), ("NVDA", "NVIDIA Corp.", 20),
            ("AMZN", "Amazon.com Inc.", 9), ("GOOGL", "Alphabet Inc. A", 10), ("VOO", "Vanguard S&P 500 ETF", 8),
            ("VT", "Vanguard Total World ETF", 25), ("BRK.B", "Berkshire Hathaway B", 3), ("TSLA", "Tesla Inc.", 4),
            ("IWDA", "iShares Core MSCI World", 15), ("WALMEX", "Walmart de México", 300)]
    return [_stock(t, n, q, p) for (t, n, q), p in zip(held, prices)]


NORTHWIND_1 = [231.40, 452.10, 141.25, 201.30, 178.60, 512.75, 118.40, 471.20, 255.90, 98.30, 3.45]
NORTHWIND_2 = [236.85, 449.70, 146.10, 204.95, 181.20, 519.30, 119.65, 474.80, 248.35, 99.10, 3.52]


def _quetzal(prices: list[float]) -> list[dict]:
    held = [("BTC", "Bitcoin", 0.0425), ("ETH", "Ethereum", 1.2), ("SOL", "Solana", 18.5), ("USDC", "USD Coin", 1500)]
    return [_stock(t, n, q, p, qty_dec=4 if q < 100 else 0) for (t, n, q), p in zip(held, prices)]


def _screen(rows: list[dict], *, brand: str, color: str, kind: str, layout: str, theme: str, locale: str,
            currency: str, seed: int, total: Optional[float], scrolled: bool = False):
    specs = rows if rows and "value_str" in rows[0] else dress_specs(rows, random.Random(seed), currency, locale)
    return _render(specs, kind=kind, layout=layout, theme=theme, locale=locale, currency=currency, brand=brand,
                   color=color, total_str=format_money(total, currency, locale) if total is not None else "",
                   total_change=1.24, first=160 if scrolled else FIRST_ROW[layout], scrolled=scrolled)


def _reading(rows: list[dict], *, brand: str, currency: str, locale: str, total: Optional[float],
             is_partial: bool = False, layout: str = "list") -> Snapshot:
    """What a correct read of the screen returns. The list layout shows quantity and value but no unit price."""
    pos = [r["pos"] if layout != "list" else r["pos"].model_copy(update={"price": None}) for r in rows]
    return Snapshot(account_name=brand, currency=currency, currency_symbol=SYMBOLS.get((locale, currency), currency),
                    displayed_total=total, positions=pos, is_partial=is_partial)


def _northwind_pair(prices, stem: str, seed: int) -> list[tuple[str, object, Snapshot]]:
    rows = dress_specs(_northwind(prices), random.Random(seed), "USD", "en_US")  # once: the overlap looks the same
    total = round(sum(r["pos"].value for r in rows), 2)
    kw = dict(brand="Northwind Invest", color="#1F6FEB", kind="broker", layout="list", theme="light",
              locale="en_US", currency="USD")
    # top screen: header, total and rows 1-8 (the 9th is cut by the nav bar); bottom screen: scrolled, rows 7-11
    top = _screen(rows, seed=seed, total=total, **kw)
    bottom = _screen(rows[6:], seed=seed, total=None, scrolled=True, **kw)
    read = dict(brand=kw["brand"], currency="USD", locale="en_US")
    return [(f"{stem}_1_top.png", top, _reading(rows[:8], total=total, is_partial=True, **read)),
            (f"{stem}_2_bottom.png", bottom, _reading(rows[6:], total=None, **read))]


def _round(n: int) -> list[tuple[str, object, Snapshot]]:
    q_kw = dict(brand="Quetzal Wallet", color="#F59E0B", kind="crypto", layout="cards", theme="dark",
                locale="es_ES", currency="EUR")
    q_read = dict(brand="Quetzal Wallet", currency="EUR", locale="es_ES", layout="cards")
    if n == 1:
        q = _quetzal([87950.00, 3120.50, 162.40, 0.92])
        q_total = round(sum(r["pos"].value for r in q), 2)
        bank = [_bank("Cuenta nómina", 48250.30, 4821), _bank("Ahorro", 125000.00, 9034),
                _bank("Fondo de emergencia", 60400.00, 1177)]
        b_total = round(sum(r["pos"].value for r in bank), 2)
        b_kw = dict(brand="Banco Aurora", color="#0891B2", kind="bank", layout="list", theme="light",
                    locale="es_MX", currency="MXN")
        return [*_northwind_pair(NORTHWIND_1, "northwind", 11),
                ("quetzal.png", _screen(q, seed=21, total=q_total, **q_kw), _reading(q, total=q_total, **q_read)),
                ("aurora.png", _screen(bank, seed=31, total=b_total, **b_kw),
                 _reading(bank, brand="Banco Aurora", currency="MXN", locale="es_MX", total=b_total))]
    # round 2
    q = _quetzal([91200.00, 3215.80, 158.90, 0.93])
    q_total = round(sum(r["pos"].value for r in q), 2)
    misread = _reading(q, total=q_total, **q_read)
    eth = misread.positions[1]
    misread.positions[1] = eth.model_copy(update={"value": round(eth.value / 10, 2)})  # a dropped digit
    other = [_bank("Checking", 3410.55, 2290), _bank("Savings", 12800.00, 6612)]
    o_total = round(sum(r["pos"].value for r in other), 2)
    o_kw = dict(brand="Nordlicht Bank", color="#334155", kind="bank", layout="list", theme="light",
                locale="en_US", currency="EUR")
    return [*_northwind_pair(NORTHWIND_2, "northwind_update", 41),
            ("quetzal_update.png", _screen(q, seed=51, total=q_total, **q_kw), misread),
            # filed as Banco Aurora's update, but it is another bank's app
            ("aurora_update.png", _screen(other, seed=61, total=o_total, **o_kw),
             _reading(other, brand="Nordlicht Bank", currency="EUR", locale="en_US", total=o_total))]


def write_round(home: Path, n: int) -> list[Path]:
    """Draw round n into home/inbox and record each image's scripted reading by its hash."""
    inbox = home / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = home / READINGS
    readings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    written = []
    for name, img, reading in _round(n):
        out = inbox / name
        img.save(out, optimize=False)
        readings[hashlib.sha256(out.read_bytes()).hexdigest()] = reading.model_dump(mode="json")
        written.append(out)
    path.write_text(json.dumps(readings, indent=1, ensure_ascii=False), encoding="utf-8")
    return written


def setup(home: Path) -> bool:
    """Create the demo (accounts + round 1) once. Returns True if it was created now."""
    if (home / MARKER).exists():
        return False
    home.mkdir(parents=True, exist_ok=True)
    if any(home.iterdir()):
        raise SystemExit(f"{home} is not empty and is not a folio demo folder; set FOLIO_DEMO_HOME to another folder")
    (home / MARKER).write_text("folio demo data: fictional, safe to delete\n", encoding="utf-8")
    store = Store(home / "folio.db")
    for name, cur in ACCOUNTS:
        store.add_account(name, cur)
    store.db.close()
    write_round(home, 1)
    return True


def reset(home: Path) -> None:
    if not (home / MARKER).exists():
        raise SystemExit(f"{home} is not a folio demo folder; nothing deleted")
    try:
        shutil.rmtree(home)
    except PermissionError as e:  # Windows: the running server still has the database open
        raise SystemExit(f"could not delete {home} ({e.strerror}); stop the folio server first") from e


class DemoExtractor:
    """Returns the scripted reading of a demo screenshot. Any other image is refused, never guessed."""
    name = "demo"

    def __init__(self, home: Path):
        self.home = home

    def extract(self, image_path: Path, context: Optional[AccountContext] = None) -> ExtractionResult:
        readings = json.loads((self.home / READINGS).read_text(encoding="utf-8"))
        sha = hashlib.sha256(Path(image_path).read_bytes()).hexdigest()
        if sha not in readings:
            raise ValueError("demo mode only reads the demo screenshots in "
                             f"{self.home / 'inbox'}; run without FOLIO_DEMO to read real ones")
        return ExtractionResult(Snapshot.model_validate(readings[sha]))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["setup", "next", "reset"])
    a = ap.parse_args()
    home = demo_home()
    if a.command == "setup":
        print(f"created the demo in {home}" if setup(home) else f"the demo already exists in {home}")
    elif a.command == "next":
        setup(home)
        if (home / "inbox" / "quetzal_update.png").exists():
            print("round 2 is already in the inbox")
            return
        for p in write_round(home, 2):
            print(f"added {p}")
    else:
        reset(home)
        print(f"deleted {home}")


if __name__ == "__main__":
    main()
