"""MCP server: lets Claude (Claude Desktop, Claude Code, any MCP client) keep the portfolio up to date.

Claude acts as the agent: it picks the account, imports screenshots, shows the user what changed and what was
flagged, and answers questions. The tools keep the guarantees: numbers are read by one vision call and checked in
code, nothing is saved until approved, a flagged import needs the user's explicit OK, and every total is computed
here, never by the model.

Run: python -m folio.mcp_server   (stdio; needs ANTHROPIC_API_KEY to import screenshots)
Data: FOLIO_HOME (default ~/.folio) holds folio.db and the extraction cache; FOLIO_INBOX (default FOLIO_HOME/inbox)
is the folder list_new_screenshots looks in.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .app import Folio, FolioError
from .store import Store, folio_home

INSTRUCTIONS = """Keeps the user's multi-account portfolio up to date from screenshots of bank, broker and crypto apps.
Workflow: list_accounts (add_account if the app is new, asking the user for the account's currency) ->
import_screenshot (all screenshots of one account's scrolled list in ONE call) -> show the user the totals, the changes, any review_reasons and, if completeness is 'unverified', ask whether every holding is listed -> approve_import only after the
user says yes -> reject_import otherwise. If import_screenshot returns auto_approved=true, the user has turned on
auto-approval of clean imports: it is already saved, so tell them so with the total and the changes, and that
reject_import undoes it. Never approve a flagged import on your own judgment, and never correct or
compute amounts yourself: quote the numbers the tools return."""

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def _explained(fn):
    """Pass the workflow's refusals to the model as tool errors it can read and act on ('ask the user first',
    'add the account'). Anything else is a crash, whose text the SDK keeps on the server."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except FolioError as e:
            raise ToolError(str(e)) from e
    return wrapper


# Tools return one object, never a bare list: MCP sends a list as one content block per item, and an empty
# list as no content at all, so 'no accounts yet' would reach the model as an empty result.
def build_server(folio: Folio, extra_instructions: str = "") -> MCPServer:
    mcp = MCPServer("folio", instructions=INSTRUCTIONS + extra_instructions)
    tool = lambda annotations: lambda fn: mcp.tool(annotations=annotations)(_explained(fn))  # noqa: E731

    @tool(READ)
    def list_accounts() -> dict:
        """List the user's accounts with their currency, latest approved total, its date, and pending imports."""
        return {"accounts": folio.list_accounts()}

    @tool(WRITE)
    def add_account(name: str, currency: str) -> dict:
        """Add an account. currency is the ISO 4217 code the app shows amounts in (USD, EUR, MXN...): ask the user,
        don't guess from a '$' sign. It is used to read ambiguous symbols in every later screenshot."""
        return folio.add_account(name, currency)

    @tool(READ)
    def list_new_screenshots() -> dict:
        """Image files in the user's screenshot inbox folder that haven't been imported yet."""
        return {"screenshots": folio.list_screenshots()}

    @tool(ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True))
    def import_screenshot(account: str, image_paths: list[str]) -> dict:
        """Read the screenshots of ONE account (PNG/JPEG/WebP/GIF file paths) and save them as ONE PENDING import.
        Usually one path. If the account's list is too long for one screen and the user scrolled, pass all its
        screenshots together, top first: never import them separately, since each import replaces the account's
        state. Overlapping rows are merged in code; conflicts and missing parts are flagged.
        Check 'completeness': if it is 'unverified', no total was on screen to prove every holding was captured
        (a list cut off between two rows looks complete), so ask the user whether all their holdings are listed
        before approving.
        Returns the positions and total read, changes since the last approved import, and review_reasons from the
        checks (arithmetic, currency, account name, jumps, duplicates). Nothing changes until approve_import, unless
        the user turned on auto-approval and the import is clean: then auto_approved is true and it is already saved."""
        return folio.import_screenshot(account, image_paths)

    @tool(READ)
    def list_pending_imports() -> dict:
        """Imports waiting for the user's approval, with their review_reasons."""
        return {"pending_imports": folio.pending_imports()}

    @tool(WRITE)
    def approve_import(import_id: int, user_accepted_review_reasons: bool = False,
                       user_confirmed_all_holdings_listed: bool = False) -> dict:
        """Make a pending import the account's current state. Call only after the user has seen the result and said
        yes. If the import has review_reasons, set user_accepted_review_reasons=true only when the user, having read
        them, confirms the numbers are right. Set user_confirmed_all_holdings_listed=true only when the user says the
        listed holdings are ALL they hold in this account: required when completeness is 'unverified', and on a
        'cut_off' import it records the list as complete (the user can see the app; the read can't)."""
        return folio.approve_import(import_id, user_accepted_review_reasons, user_confirmed_all_holdings_listed)

    @tool(WRITE)
    def reject_import(import_id: int, reason: str = "") -> dict:
        """Discard a pending import (wrong numbers, wrong account, unclear screenshot). The portfolio is unchanged.
        Also undoes an auto-approved import while it is still the account's latest: the previous state returns."""
        return folio.reject_import(import_id, reason)

    @tool(READ)
    def portfolio_summary(base_currency: Optional[str] = None,
                          fx_rates: Optional[dict[str, float]] = None) -> dict:
        """Totals per account and per currency, and holdings merged across accounts, from approved imports.
        To get one grand total and allocation percentages, pass base_currency and fx_rates as units of base_currency
        per 1 unit of each other currency, e.g. base_currency='EUR', fx_rates={'USD': 0.92, 'MXN': 0.05}. No rates
        are fetched: say which rates were used when you quote a converted total."""
        return folio.portfolio_summary(base_currency, fx_rates)

    @tool(READ)
    def account_history(account: str) -> dict:
        """An account's approved totals over time, with the change between imports."""
        return {"account": account, "history": folio.account_history(account)}

    return mcp


def main() -> None:
    auto = os.environ.get("FOLIO_AUTO_APPROVE", "").strip().lower()
    if auto not in ("", "off", "clean"):
        raise SystemExit(f"FOLIO_AUTO_APPROVE must be 'clean' or 'off', not {auto!r}")
    if os.environ.get("FOLIO_DEMO", "").strip().lower() in ("1", "true", "yes"):
        # fictional accounts and scripted readings in their own folder: never mixed with real data, no API key
        from . import demo
        home = demo.demo_home()
        demo.setup(home)
        folio = Folio(Store(home / "folio.db"), demo.DemoExtractor(home), home / "inbox",
                      auto_approve_clean=auto == "clean")
        build_server(folio, demo.INSTRUCTIONS).run()
        return
    from .extractors.claude import ClaudeExtractor

    home = folio_home()
    inbox = Path(os.environ.get("FOLIO_INBOX") or home / "inbox")
    folio = Folio(Store(home / "folio.db"), lambda: ClaudeExtractor(cache_dir=home / "cache"), inbox,
                  auto_approve_clean=auto == "clean")
    build_server(folio).run()


if __name__ == "__main__":
    main()
