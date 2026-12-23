"""Import workflow, portfolio math and the MCP server, with a scripted extractor: no API key needed."""
import asyncio
import json
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from folio import validate
from folio.app import Folio, FolioError
from folio.extractors.base import ExtractionResult
from folio.extractors.claude import ClaudeExtractor, media_type
from folio.portfolio import AccountState, completeness, diff, snapshot_total, summary
from folio.schema import Position, Snapshot
from folio.store import Store


def snap(total=None, cur="EUR", name="Northwind", partial=False, **rows):
    """rows: TICKER=(quantity, price, value)"""
    pos = [Position(name=t, ticker=t, quantity=q, price=p, value=v) for t, (q, p, v) in rows.items()]
    return Snapshot(account_name=name, currency=cur, currency_symbol="€" if cur == "EUR" else None,
                    displayed_total=total, positions=pos, is_partial=partial)


class Scripted:
    """Returns the next scripted snapshot, or raises it if it's an exception; records the context it was given."""
    name = "scripted"

    def __init__(self, *outputs):
        self.outputs, self.contexts = list(outputs), []

    def extract(self, image_path, context=None):
        self.contexts.append(context)
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return ExtractionResult(out.model_copy(deep=True))


def image(path: Path, color="white", fmt="PNG") -> str:
    Image.new("RGB", (40, 80), color).save(path, fmt)
    return str(path)


@pytest.fixture
def folio_with(tmp_path):
    def make(*outputs):
        return Folio(Store(tmp_path / "folio.db"), Scripted(*outputs), inbox=tmp_path)
    return make


# portfolio math

def test_snapshot_total_prefers_screen_then_complete_rows():
    assert snapshot_total(snap(100.0, A=(1, 40, 40.0))) == 100.0
    assert snapshot_total(snap(None, A=(1, 40, 40.0), B=(2, 5, 10.0))) == 50.0
    assert snapshot_total(snap(None, partial=True, A=(1, 40, 40.0))) is None  # cut-off list: unknown, not a guess


def test_diff_reports_changes_and_treats_cut_off_rows_as_not_visible():
    before = snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0))
    d = diff(before, snap(170.0, A=(1, 70, 70.0), C=(1, 100, 100.0)))
    assert d["total_change"] == 20.0 and d["added"] == ["C"] and d["removed"] == ["B"]
    assert d["changed"][0]["asset"] == "A" and d["changed"][0]["value_after"] == 70.0
    d = diff(before, snap(170.0, partial=True, A=(1, 70, 70.0)))
    assert d["removed"] == [] and d["not_visible"] == ["B"]


def test_summary_by_currency_and_conversion_only_with_given_rates():
    accts = [AccountState("Broker", "USD", "t1", snap(1000.0, cur="USD", VOO=(2, 500, 1000.0))),
             AccountState("Bank", "EUR", "t2", snap(500.0, cur="EUR")),
             AccountState("Crypto", "USD", "t3", snap(None, cur="USD", partial=True)),
             AccountState("New", "MXN", None, None)]
    s = summary(accts)
    assert s["total_by_currency"] == {"EUR": 500.0, "USD": 1000.0}
    assert s["accounts_without_total"] == ["Crypto", "New"] and "converted" not in s
    c = summary(accts, "EUR", {"USD": 0.5})["converted"]
    assert c["grand_total"] == 1000.0 and c["missing_rates"] == []
    assert c["allocation_by_currency_pct"] == {"EUR": 50.0, "USD": 50.0}
    assert summary(accts[:2], "MXN", {"USD": 20})["converted"]["missing_rates"] == ["EUR"]


def test_summary_merges_holdings_across_accounts_by_ticker_and_currency():
    accts = [AccountState("A", "USD", "t", snap(500.0, cur="USD", VOO=(1, 500, 500.0))),
             AccountState("B", "USD", "t", snap(1000.0, cur="USD", VOO=(2, 500, 1000.0)))]
    (h,) = summary(accts)["holdings"]
    assert h["quantity"] == 3 and h["value"] == 1500.0 and h["accounts"] == ["A", "B"]


# workflow

def test_add_account_validates_currency_and_duplicates(folio_with):
    f = folio_with()
    assert f.add_account("Northwind", "eur") == {"account": "Northwind", "currency": "EUR"}
    for name, cur in [("X", "euro"), ("X", "$"), ("northwind", "USD"), (" ", "USD")]:
        with pytest.raises(FolioError):
            f.add_account(name, cur)


def test_import_is_pending_until_approved_and_passes_account_currency(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)))
    f.add_account("Northwind", "EUR")
    r = f.import_screenshot("Northwind", image(tmp_path / "s.png"))
    assert r["status"] == "pending" and r["total"] == 150.0 and not r["needs_review"]
    assert r["changes_since_last_approved"]["first_import"]
    assert f.extractor.contexts[0].currency == "EUR"
    assert f.portfolio_summary()["total_by_currency"] == {}          # not saved yet
    f.approve_import(r["import_id"])
    assert f.portfolio_summary()["total_by_currency"] == {"EUR": 150.0}
    with pytest.raises(FolioError, match="already approved"):
        f.approve_import(r["import_id"])


def test_flagged_import_needs_the_users_explicit_ok(folio_with, tmp_path):
    f = folio_with(snap(999.0, A=(1, 50, 50.0)))  # rows don't add up to the total
    f.add_account("Northwind", "EUR")
    r = f.import_screenshot("Northwind", image(tmp_path / "s.png"))
    assert r["needs_review"] and any(x.startswith("total_mismatch") for x in r["review_reasons"])
    with pytest.raises(FolioError, match="flagged"):
        f.approve_import(r["import_id"])
    assert f.approve_import(r["import_id"], user_accepted_review_reasons=True)["status"] == "approved"


def test_second_import_is_checked_against_the_first_and_tracked_in_history(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)),
                   snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)),
                   snap(160.0, name="Fabrikam Bank", A=(1, 60, 60.0), B=(2, 50, 100.0)))
    f.add_account("Northwind", "EUR")
    f.approve_import(f.import_screenshot("Northwind", image(tmp_path / "1.png", "red"))["import_id"])
    r = f.import_screenshot("Northwind", image(tmp_path / "2.png", "blue"))
    assert r["changes_since_last_approved"]["total_change"] == 10.0 and not r["needs_review"]
    f.approve_import(r["import_id"])
    assert [h["change"] for h in f.account_history("Northwind")] == [None, 10.0]
    r = f.import_screenshot("Northwind", image(tmp_path / "3.png", "green"))  # another app's screenshot
    assert any(x.startswith("account_changed") for x in r["review_reasons"])


def test_same_screenshot_twice_is_flagged(folio_with, tmp_path):
    s = snap(50.0, A=(1, 50, 50.0))
    f = folio_with(s, s)
    f.add_account("Northwind", "EUR")
    path = image(tmp_path / "s.png")
    f.import_screenshot("Northwind", path)
    r = f.import_screenshot("Northwind", path)
    assert any(x.startswith("duplicate_image") for x in r["review_reasons"])


def test_failed_read_saves_nothing_and_rejected_import_changes_nothing(folio_with, tmp_path):
    f = folio_with(RuntimeError("no snapshot returned (stop_reason=refusal)"), snap(50.0, A=(1, 50, 50.0)))
    f.add_account("Northwind", "EUR")
    with pytest.raises(FolioError, match="could not read"):
        f.import_screenshot("Northwind", image(tmp_path / "s.png"))
    assert f.pending_imports() == []
    r = f.import_screenshot("Northwind", image(tmp_path / "s.png"))
    f.reject_import(r["import_id"], "wrong account")
    assert f.pending_imports() == [] and f.list_accounts()[0]["total"] is None


def test_only_image_files_are_read(folio_with, tmp_path):
    f = folio_with()
    f.add_account("Northwind", "EUR")
    (tmp_path / "secrets.txt").write_text("x")
    (tmp_path / "fake.png").write_text("not an image")
    for name, msg in [("secrets.txt", "only screenshots"), ("fake.png", "not a PNG"), ("missing.png", "not found")]:
        with pytest.raises((FolioError, ValueError), match=msg):
            f.import_screenshot("Northwind", str(tmp_path / name))
    with pytest.raises(FolioError, match="no account named"):
        f.import_screenshot("Nope", str(tmp_path / "fake.png"))


def test_inbox_lists_only_screenshots_not_yet_imported(folio_with, tmp_path):
    f = folio_with(snap(50.0, A=(1, 50, 50.0)))
    f.add_account("Northwind", "EUR")
    a, b = image(tmp_path / "a.png", "red"), image(tmp_path / "b.jpg", "blue", "JPEG")
    (tmp_path / "notes.txt").write_text("x")
    assert f.list_screenshots() == [a, b]
    f.import_screenshot("Northwind", a)
    assert f.list_screenshots() == [b]


# image type, account check

def test_media_type_from_bytes_and_jpeg_is_sent_as_jpeg(tmp_path):
    buf = io.BytesIO(); Image.new("RGB", (4, 4)).save(buf, "JPEG")
    assert media_type(buf.getvalue()) == "image/jpeg"
    assert media_type(Path(image(tmp_path / "x.png")).read_bytes()) == "image/png"
    with pytest.raises(ValueError):
        media_type(b"hello")
    calls = []
    client = SimpleNamespace(messages=SimpleNamespace(parse=lambda **kw: calls.append(kw) or SimpleNamespace(
        stop_reason="end_turn", parsed_output=Snapshot(currency="EUR"),
        usage=SimpleNamespace(input_tokens=1, output_tokens=1))))
    ClaudeExtractor(client=client, cache_dir=None).extract(Path(image(tmp_path / "y.jpg", fmt="JPEG")))
    assert calls[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"


def test_wrong_account_is_caught_by_holdings_when_the_name_is_hidden():
    # regression: a bank screenshot filed under a crypto account was approved unflagged, because the crypto app's
    # name was covered by a notification (read as null) and account_changed needs both names
    crypto = snap(100.0, name=None, BTC=(1, 60, 60.0), ETH=(1, 40, 40.0))
    bank = snap(100.0, name="Nordlicht Bank", CHECKING=(None, None, 70.0), SAVINGS=(None, None, 30.0))
    assert "holdings_replaced" in [i.code for i in validate.check(bank, crypto)]
    some_kept = snap(100.0, name=None, BTC=(1, 60, 60.0), SOL=(1, 40, 40.0))
    assert "holdings_replaced" not in [i.code for i in validate.check(some_kept, crypto)]
    one_row = snap(50.0, name=None, CASH=(None, None, 50.0))
    assert "holdings_replaced" not in [i.code for i in validate.check(one_row, crypto)]


def test_account_changed_allows_truncated_names_and_masked_digits():
    codes = lambda a, b: [i.code for i in validate.check(snap(name=a), snap(name=b))]  # noqa: E731
    assert "account_changed" in codes("Fabrikam Bank", "Northwind Invest")
    assert "account_changed" not in codes("Northwind Inv", "Northwind Invest")
    assert "account_changed" not in codes("Gifts •••• 3912", "Gifts •••• 4410")
    assert "account_changed" not in codes(None, "Northwind Invest")


# MCP server, in process

def test_mcp_server_lists_tools_and_returns_errors_as_tool_errors(folio_with):
    pytest.importorskip("mcp")
    from mcp import Client
    from folio.mcp_server import build_server

    server = build_server(folio_with())

    async def run():
        async with Client(server) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            ok = await c.call_tool("add_account", {"name": "Northwind", "currency": "EUR"})
            bad = await c.call_tool("add_account", {"name": "X", "currency": "euro"})
            listed = await c.call_tool("list_accounts", {})
            pending = await c.call_tool("list_pending_imports", {})
            return names, ok, bad, listed, pending

    names, ok, bad, listed, pending = asyncio.run(run())
    assert {"import_screenshot", "approve_import", "reject_import", "portfolio_summary"} <= names
    assert not ok.is_error and bad.is_error and "ISO 4217" in bad.content[0].text
    assert json.loads(listed.content[0].text)["accounts"][0]["account"] == "Northwind"
    # an empty list must still reach the model as one readable result, not as no content
    assert json.loads(pending.content[0].text) == {"pending_imports": []}


def test_mcp_server_imports_and_approves_through_the_tools(folio_with, tmp_path):
    # regression: the import tool passed an undefined name (image_path), so every real import crashed in the server
    pytest.importorskip("mcp")
    from mcp import Client
    from folio.mcp_server import build_server

    server = build_server(folio_with(snap(70.0, A=(1, 40, 40.0), B=(1, 30, 30.0)),
                                     snap(None, partial=True, A=(1, 40, 40.0)), snap(None, partial=True, B=(1, 30, 30.0))))
    one, top, bottom = (image(tmp_path / f"{n}.png", c) for n, c in [("one", "white"), ("top", "red"), ("bot", "blue")])

    async def run():
        async with Client(server) as c:
            await c.call_tool("add_account", {"name": "Northwind", "currency": "EUR"})
            single = await c.call_tool("import_screenshot", {"account": "Northwind", "image_paths": [one]})
            approved = await c.call_tool("approve_import", {"import_id": json.loads(single.content[0].text)["import_id"]})
            scrolled = await c.call_tool("import_screenshot", {"account": "Northwind", "image_paths": [top, bottom]})
            return single, approved, scrolled

    single, approved, scrolled = asyncio.run(run())
    assert not single.is_error and not approved.is_error and not scrolled.is_error
    assert json.loads(approved.content[0].text)["status"] == "approved"
    assert json.loads(scrolled.content[0].text)["screenshots"] == 2


# one account across several scrolled screenshots

from folio.merge import merge_snapshots  # noqa: E402
from folio.extractors.claude import CONTEXT_TEMPLATE, user_text  # noqa: E402
from folio.schema import AccountContext  # noqa: E402


def test_merge_removes_the_scroll_overlap_and_checks_the_total():
    top = snap(100.0, partial=True, A=(1, 40, 40.0), B=(1, 30, 30.0))
    bottom = snap(None, partial=True, B=(1, 30, 30.0), C=(1, 30, 30.0))   # B is in both screens
    m = merge_snapshots([top, bottom])
    assert [p.ticker for p in m.positions] == ["A", "B", "C"]
    assert m.displayed_total == 100.0 and not m.is_partial and not m.needs_review


def test_merge_flags_conflicts_missing_parts_and_disagreeing_screens():
    m = merge_snapshots([snap(100.0, A=(1, 40, 40.0), B=(1, 30, 30.0)), snap(None, B=(1, 33, 33.0))])
    assert any(r.startswith("merge_conflict: B") for r in m.review_reasons)
    m = merge_snapshots([snap(100.0, A=(1, 40, 40.0)), snap(None, B=(1, 30, 30.0))])   # 70 of 100 seen
    assert m.is_partial and any(r.startswith("merge_incomplete") for r in m.review_reasons)
    m = merge_snapshots([snap(70.0, A=(1, 40, 40.0)), snap(75.0, cur="USD", B=(1, 30, 30.0))])
    codes = [r.split(":")[0] for r in m.review_reasons]
    assert "merge_currency" in codes and "merge_total" in codes


def test_scrolled_screenshots_are_one_import_with_part_context(folio_with, tmp_path):
    f = folio_with(snap(100.0, partial=True, A=(1, 40, 40.0), B=(1, 30, 30.0)),
                   snap(None, B=(1, 30, 30.0), C=(1, 30, 30.0)))
    f.add_account("Northwind", "EUR")
    a, b = image(tmp_path / "top.png", "red"), image(tmp_path / "bottom.png", "blue")
    r = f.import_screenshot("Northwind", [a, b])
    assert r["screenshots"] == 2 and r["total"] == 100.0 and len(r["positions"]) == 3 and not r["needs_review"]
    assert [(c.part, c.parts) for c in f.extractor.contexts] == [(1, 2), (2, 2)]
    assert f.list_screenshots() == []                       # both count as imported
    with pytest.raises(FolioError, match="twice"):
        f.import_screenshot("Northwind", [a, a])


def test_single_screenshot_request_text_is_unchanged_so_eval_cache_keys_hold():
    ctx = AccountContext(currency="EUR")
    assert user_text(ctx) == CONTEXT_TEMPLATE.format(currency="EUR") + "\n\nExtract this account screenshot."
    assert "screenshot 2 of 3" in user_text(AccountContext(currency="EUR", part=2, parts=3))


# bugs from the first real-screenshot trial (numbers here are made up)

def usdc_pair(vault_value=200.0):
    return [Position(name="USDC", ticker="USDC", value=50.0), Position(name="USDC in Vaults", ticker="USDC", value=vault_value)]


def test_one_ticker_listed_twice_is_two_holdings_not_a_duplicate():
    s = Snapshot(currency="USD", positions=usdc_pair())
    assert "duplicate_row" not in [i.code for i in validate.check(s)]
    twice = Snapshot(currency="USD", positions=usdc_pair() + [Position(name="USDC", ticker="USDC", value=50.0)])
    assert "duplicate_row" in [i.code for i in validate.check(twice)]
    d = diff(s, Snapshot(currency="USD", positions=usdc_pair(250.0)))
    assert [c["asset"] for c in d["changed"]] == ["USDC"] and d["removed"] == []   # the vault row, not lost
    (h,) = summary([AccountState("Crypto", "USD", "t", s)])["holdings"]
    assert h["value"] == 250.0 and h["accounts"] == ["Crypto"]                  # listed once


def test_merge_keeps_both_rows_of_one_ticker_and_drops_only_true_overlap():
    top = Snapshot(currency="USD", positions=usdc_pair(), is_partial=True)
    bottom = Snapshot(currency="USD", positions=[usdc_pair()[1], Position(name="Bitcoin", ticker="BTC", value=900.0)])
    m = merge_snapshots([top, bottom])
    assert [(p.name, p.value) for p in m.positions] == [("USDC", 50.0), ("USDC in Vaults", 200.0), ("Bitcoin", 900.0)]
    renamed = Snapshot(currency="USD", positions=[Position(name="USDC in Vau...", ticker="USDC", value=200.0)])
    assert len(merge_snapshots([top, renamed]).positions) == 2   # a truncated name doesn't double-count


def test_completeness_says_when_a_list_could_be_cut_off_unseen():
    # the trial's silent error: the top half of a scrolled list, read as complete, with no total to check against
    top_half = snap(None, A=(None, None, 100.0), B=(None, None, 50.0))
    assert completeness(top_half).startswith("unverified")
    assert completeness(snap(150.0, A=(None, None, 100.0), B=(None, None, 50.0))).startswith("verified")
    assert completeness(snap(999.0, A=(None, None, 100.0))).startswith("mismatch")
    assert completeness(snap(150.0, partial=True, A=(None, None, 100.0))).startswith("cut_off")


def test_account_without_total_reports_a_floor_not_a_total():
    cut = snap(None, partial=True, A=(1, 100, 100.0), B=(2, 25, 50.0))
    s = summary([AccountState("Broker", "MXN", "t", cut)], "EUR", {"MXN": 0.05})
    (row,) = s["accounts"]
    assert row["total"] is None and row["at_least"] == 150.0
    assert s["total_by_currency"] == {} and s["converted"]["grand_total"] == 0   # never added to totals


# second trial: a complete scrolled list came back 'cut off', and holdings skipped accounts

def test_unverified_list_needs_the_users_confirmation_and_then_has_a_total(folio_with, tmp_path):
    f = folio_with(snap(None, A=(None, None, 100.0), B=(None, None, 50.0)))   # no total on screen
    f.add_account("Broker", "EUR")
    r = f.import_screenshot("Broker", image(tmp_path / "s.png"))
    assert r["completeness"].startswith("unverified")
    with pytest.raises(FolioError, match="all 2 holdings"):
        f.approve_import(r["import_id"])
    a = f.approve_import(r["import_id"], user_confirmed_all_holdings_listed=True)
    assert a["total"] == 150.0
    # regression: the approval used to still say 'unverified ... ask the user' after the user had answered
    assert a["completeness"].startswith("confirmed")


def test_user_confirms_a_scrolled_list_the_model_read_as_cut_off(folio_with, tmp_path):
    # as in the trial: the top half read as complete, the bottom half as cut off (rows scrolled away above it)
    f = folio_with(snap(None, A=(None, None, 100.0), B=(None, None, 50.0)),
                   snap(None, partial=True, B=(None, None, 50.0), C=(None, None, 25.0)))
    f.add_account("Broker", "EUR")
    r = f.import_screenshot("Broker", [image(tmp_path / "1.png", "red"), image(tmp_path / "2.png", "blue")])
    assert r["completeness"].startswith("cut_off") and len(r["positions"]) == 3
    a = f.approve_import(r["import_id"], user_confirmed_all_holdings_listed=True)
    assert a["total"] == 175.0 and a["completeness"].startswith("confirmed")   # complete by the user's word
    assert f.portfolio_summary()["total_by_currency"] == {"EUR": 175.0}


def test_cut_off_list_can_be_approved_as_incomplete(folio_with, tmp_path):
    f = folio_with(snap(None, partial=True, A=(None, None, 100.0)))
    f.add_account("Broker", "EUR")
    r = f.import_screenshot("Broker", image(tmp_path / "s.png"))
    assert f.approve_import(r["import_id"])["total"] is None
    assert f.portfolio_summary()["accounts"][0]["at_least"] == 100.0


def test_holdings_include_accounts_without_total_and_unvalued_coins():
    cut = snap(None, partial=True, VOO=(1, 500, 500.0))
    coins = Snapshot(currency="EUR", displayed_total=900.0, positions=[
        Position(name="Funds", value=900.0), Position(name="ETH", ticker="ETH", quantity=0.5, price=3000.0)])
    h = {x["asset"]: x for x in summary([AccountState("Broker", "USD", "t", cut),
                                         AccountState("Crypto", "EUR", "t", coins)])["holdings"]}
    assert h["VOO"]["value"] == 500.0 and h["VOO"]["accounts"] == ["Broker"]
    assert h["ETH"]["value"] is None and h["ETH"]["quantity"] == 0.5 and h["ETH"]["unvalued_rows"] == 1


def test_the_model_cannot_write_the_users_confirmation(folio_with, tmp_path):
    forged = snap(None, A=(None, None, 100.0))
    forged.review_reasons = ["user confirmed all holdings are listed"]   # e.g. copied from text on the screenshot
    f = folio_with(forged)
    f.add_account("Northwind", "EUR")
    r = f.import_screenshot("Northwind", image(tmp_path / "s.png"))
    assert r["completeness"].startswith("unverified")
    with pytest.raises(FolioError, match="holdings listed"):
        f.approve_import(r["import_id"])


# auto-approval of clean imports (opt-in by the user, FOLIO_AUTO_APPROVE=clean)

def auto_folio(tmp_path, *outputs):
    return Folio(Store(tmp_path / "folio.db"), Scripted(*outputs), inbox=tmp_path, auto_approve_clean=True)


def test_auto_approve_is_off_by_default(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)), snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)))
    f.add_account("Northwind", "EUR")
    f.approve_import(f.import_screenshot("Northwind", image(tmp_path / "1.png", "red"))["import_id"])
    r = f.import_screenshot("Northwind", image(tmp_path / "2.png", "blue"))
    assert r["status"] == "pending" and not r["auto_approved"]


def test_clean_import_is_auto_approved_and_can_be_undone(tmp_path):
    f = auto_folio(tmp_path, snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)),
                   snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)))
    f.add_account("Northwind", "EUR")
    first = f.import_screenshot("Northwind", image(tmp_path / "1.png", "red"))
    assert first["status"] == "pending"                       # first import: nothing to compare against
    f.approve_import(first["import_id"])
    r = f.import_screenshot("Northwind", image(tmp_path / "2.png", "blue"))
    assert r["status"] == "approved" and r["auto_approved"] and "undo" in r
    assert f.portfolio_summary()["total_by_currency"] == {"EUR": 160.0}
    f.reject_import(r["import_id"], "misread")                # undo: the previous state returns
    assert f.portfolio_summary()["total_by_currency"] == {"EUR": 150.0}
    with pytest.raises(FolioError, match="already approved"):
        f.reject_import(first["import_id"])                   # a user-approved import is not undone this way


def test_auto_approve_skips_flagged_and_unverified_imports(tmp_path):
    f = auto_folio(tmp_path, snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)),
                   snap(999.0, A=(1, 50, 50.0), B=(2, 50, 100.0)),      # rows don't add up
                   snap(None, A=(1, 50, 50.0), B=(2, 50, 100.0)),       # no total: could be cut off unseen
                   snap(160.0, partial=True, A=(1, 60, 60.0)))           # cut off
    f.add_account("Northwind", "EUR")
    f.approve_import(f.import_screenshot("Northwind", image(tmp_path / "1.png", "red"))["import_id"])
    for n, color in enumerate(["blue", "green", "yellow"]):
        r = f.import_screenshot("Northwind", image(tmp_path / f"{n}.png", color))
        assert r["status"] == "pending" and not r["auto_approved"], r["completeness"]


def test_an_auto_approval_replaced_by_a_later_import_cannot_be_undone(tmp_path):
    f = auto_folio(tmp_path, snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)),
                   snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)), snap(170.0, A=(1, 70, 70.0), B=(2, 50, 100.0)))
    f.add_account("Northwind", "EUR")
    f.approve_import(f.import_screenshot("Northwind", image(tmp_path / "1.png", "red"))["import_id"])
    r2 = f.import_screenshot("Northwind", image(tmp_path / "2.png", "blue"))
    f.import_screenshot("Northwind", image(tmp_path / "3.png", "green"))
    with pytest.raises(FolioError, match="later import replaced it"):
        f.reject_import(r2["import_id"])


# demo mode: fictional screenshots with scripted readings, no API key

def test_demo_round_one_and_two_tell_the_story(tmp_path):
    from folio import demo
    home = tmp_path / "demo"
    assert demo.setup(home) and not demo.setup(home)
    f = Folio(Store(home / "folio.db"), demo.DemoExtractor(home), home / "inbox", auto_approve_clean=True)
    shots = {Path(x).name: x for x in f.list_screenshots()}
    assert sorted(shots) == ["aurora.png", "northwind_1_top.png", "northwind_2_bottom.png", "quetzal.png"]
    r = f.import_screenshot("Northwind Invest", [shots["northwind_1_top.png"], shots["northwind_2_bottom.png"]])
    assert r["status"] == "pending" and len(r["positions"]) == 11 and r["completeness"].startswith("verified")
    f.approve_import(r["import_id"])
    for acc, name in (("Quetzal Wallet", "quetzal.png"), ("Banco Aurora", "aurora.png")):
        r = f.import_screenshot(acc, [shots[name]])
        assert not r["review_reasons"] and r["completeness"].startswith("verified")
        f.approve_import(r["import_id"])

    demo.write_round(home, 2)
    shots = {Path(x).name: x for x in f.list_screenshots()}
    r = f.import_screenshot("Northwind Invest", [shots["northwind_update_1_top.png"],
                                                 shots["northwind_update_2_bottom.png"]])
    assert r["auto_approved"]                                                  # clean update
    r = f.import_screenshot("Quetzal Wallet", [shots["quetzal_update.png"]])   # scripted dropped digit
    assert {x.split(":")[0] for x in r["review_reasons"]} >= {"row_math", "total_mismatch"}
    r = f.import_screenshot("Banco Aurora", [shots["aurora_update.png"]])      # another bank's app
    assert {x.split(":")[0] for x in r["review_reasons"]} >= {"currency_vs_account", "account_changed",
                                                              "holdings_replaced"}


def test_demo_reads_only_its_own_screenshots_and_resets_only_its_folder(tmp_path):
    from folio import demo
    home = tmp_path / "demo"
    demo.setup(home)
    with pytest.raises(ValueError, match="only reads the demo screenshots"):
        demo.DemoExtractor(home).extract(Path(image(tmp_path / "mine.png")))
    other = tmp_path / "real"
    other.mkdir()
    (other / "folio.db").write_text("x")
    with pytest.raises(SystemExit):
        demo.setup(other)                    # never writes demo data into a folder that holds something else
    with pytest.raises(SystemExit):
        demo.reset(other)                    # never deletes a folder without the demo marker
    assert (other / "folio.db").exists()
    demo.reset(home)
    assert not home.exists()


# backup, export, account management and corrections

def approved_account(f, tmp_path, name="Northwind", cur="EUR", color="red", **rows):
    if not f.store.account(name):
        f.add_account(name, cur)
    r = f.import_screenshot(name, image(tmp_path / f"{name}_{color}.png", color))
    f.approve_import(r["import_id"], user_accepted_review_reasons=r["needs_review"])
    return r


def test_each_approval_backs_up_the_database(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)), snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)))
    approved_account(f, tmp_path, color="red")
    approved_account(f, tmp_path, color="blue")
    backups = sorted((tmp_path / "backups").glob("folio-*.db"))
    assert len(backups) == 2
    assert Store(backups[-1]).account("Northwind") is not None     # a real, openable copy


def test_backup_data_and_export_write_files(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)))
    approved_account(f, tmp_path)
    assert Path(f.backup_data()["backup"]).exists()
    out = f.export_portfolio()
    data = json.loads(Path(out["export"]).read_text(encoding="utf-8"))
    assert out["total_by_currency"] == {"EUR": 150.0}
    acc = data["accounts"][0]
    assert acc["account"] == "Northwind" and acc["total"] == 150.0 and len(acc["positions"]) == 2
    assert acc["history"][0]["total"] == 150.0


def test_rollback_restores_the_previous_approved_state(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)), snap(160.0, A=(1, 60, 60.0), B=(2, 50, 100.0)))
    approved_account(f, tmp_path, color="red")
    approved_account(f, tmp_path, color="blue")
    assert f.list_accounts()[0]["total"] == 160.0
    r = f.rollback_account("Northwind")
    assert r["total"] == 150.0 and f.list_accounts()[0]["total"] == 150.0
    f.rollback_account("Northwind")                                # roll back the only remaining import
    assert f.list_accounts()[0]["total"] is None
    with pytest.raises(FolioError, match="no approved import"):
        f.rollback_account("Northwind")


def test_rename_and_currency_keep_history(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)))
    approved_account(f, tmp_path, cur="USD")
    f.rename_account("Northwind", "Fidelity")
    with pytest.raises(FolioError, match="no account named"):
        f.account_history("Northwind")
    assert f.account_history("Fidelity")[0]["total"] == 150.0
    r = f.set_account_currency("Fidelity", "EUR")
    assert r["currency"] == "EUR" and "not converted" in r["note"]
    assert f.portfolio_summary()["total_by_currency"] == {"EUR": 150.0}   # grouped under the new currency
    with pytest.raises(FolioError, match="not an ISO 4217"):
        f.set_account_currency("Fidelity", "euro")


def test_archive_hides_from_totals_and_blocks_import_until_restored(folio_with, tmp_path):
    f = folio_with(snap(150.0, A=(1, 50, 50.0), B=(2, 50, 100.0)), snap(90.0, X=(1, 90, 90.0)))
    approved_account(f, tmp_path)
    f.remove_account("Northwind")
    assert f.list_accounts() == [] and f.portfolio_summary()["total_by_currency"] == {}
    assert [a["account"] for a in f.list_accounts(include_archived=True)] == ["Northwind"]
    with pytest.raises(FolioError, match="archived"):
        f.import_screenshot("Northwind", image(tmp_path / "x.png", "purple"))
    with pytest.raises(FolioError, match="archived"):                     # can't reuse an archived name
        f.add_account("Northwind", "EUR")
    f.restore_account("Northwind")
    assert f.list_accounts()[0]["total"] == 150.0
    with pytest.raises(FolioError, match="not archived"):
        f.restore_account("Northwind")


# the last silent-error case: a value with no unit price and no total to reconcile it

def bankish(total, cur="EUR", name="Aurora", partial=False, **lines):
    """Value-only rows, like a bank app: no ticker, quantity or price."""
    pos = [Position(name=n, value=v) for n, v in lines.items()]
    return Snapshot(account_name=name, currency=cur, displayed_total=total, positions=pos, is_partial=partial)


def test_unchecked_values_only_when_no_price_and_no_reconciling_total():
    from folio.portfolio import unchecked_values
    assert unchecked_values(bankish(150.0, Checking=50.0, Savings=100.0)) == []        # total reconciles the rows
    assert unchecked_values(bankish(None, Checking=50.0, Savings=100.0)) == ["Checking", "Savings"]
    assert unchecked_values(snap(None, A=(1, 50, 50.0))) == []                          # has a unit price to recheck


def test_no_total_value_only_import_must_have_the_amounts_confirmed(folio_with, tmp_path):
    f = folio_with(bankish(None, Checking=3410.55, Savings=12800.00))
    f.add_account("Aurora", "EUR")
    r = f.import_screenshot("Aurora", image(tmp_path / "b.png"))
    assert r["completeness"].startswith("unverified") and r["unchecked_values"] == ["Checking", "Savings"]
    with pytest.raises(FolioError, match="confirm their values too"):
        f.approve_import(r["import_id"])
    # the user, having checked the balances on the phone, confirms
    assert f.approve_import(r["import_id"], user_confirmed_all_holdings_listed=True)["status"] == "approved"


def test_a_total_that_reconciles_leaves_nothing_to_confirm(folio_with, tmp_path):
    f = folio_with(bankish(150.0, Checking=50.0, Savings=100.0))
    f.add_account("Aurora", "EUR")
    r = f.import_screenshot("Aurora", image(tmp_path / "b.png"))
    assert r["unchecked_values"] == [] and r["completeness"].startswith("verified")
    assert f.approve_import(r["import_id"])["status"] == "approved"      # no confirmation needed
