"""The import workflow behind the MCP tools: screenshot -> extraction -> validators -> pending import -> approval.

Plain Python, so it is tested without an MCP client or an API key. The model only reads screenshots; deciding what
is saved is left to code and to the person approving.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from . import validate
from .extractors.base import Extractor
from .extractors.claude import media_type
from .schema import AccountContext
from .merge import merge_snapshots
from .portfolio import (USER_CONFIRMED_ALL_LISTED, AccountState, completeness, diff, snapshot_total, summary,
                        unchecked_values)
from .store import Import, Store

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_SCREENSHOTS_PER_IMPORT = 8
AUTO_APPROVED = "auto-approved: no review reasons, rows add up to the total on screen, checked against the last import"


def clean_reason(snap, prev) -> Optional[str]:
    """Why an import can't be approved without the user, or None if it is clean: nothing flagged, the rows add up to
    the total on screen (so no holding is missing), and a previous approved import to compare against (so the
    account, holdings and total-jump checks ran)."""
    if prev is None:
        return "first import for this account: nothing to compare against"
    if snap.needs_review or snap.review_reasons:
        return "flagged"
    if not completeness(snap).startswith("verified"):
        return "no total on screen that the rows add up to"
    return None


class FolioError(ValueError):
    """A request the workflow refuses; the message says what to do instead."""


def _import_view(imp: Import, account: str) -> dict:
    s = imp.snapshot
    return {
        "import_id": imp.id, "account": account, "status": imp.status, "imported_at": imp.created_at,
        "needs_review": s.needs_review, "review_reasons": s.review_reasons,
        "currency": s.currency, "displayed_total": s.displayed_total, "total": snapshot_total(s),
        "is_partial": s.is_partial, "completeness": completeness(s),
        "unchecked_values": unchecked_values(s),
        "positions": [p.model_dump(exclude={"confidence"}) for p in s.positions],
    }


class Folio:
    def __init__(self, store: Store, extractor: Callable[[], Extractor] | Extractor,
                 inbox: Optional[Path] = None, auto_approve_clean: bool = False):
        """auto_approve_clean: set by the user (FOLIO_AUTO_APPROVE=clean), never by the model."""
        self.store = store
        self.auto_approve_clean = auto_approve_clean
        self._extractor = extractor
        self.inbox = inbox

    @property
    def extractor(self) -> Extractor:
        # built on first use, so the server starts (and lists tools) without an API key
        if callable(self._extractor) and not hasattr(self._extractor, "extract"):
            self._extractor = self._extractor()
        return self._extractor

    def _account(self, name: str):
        acc = self.store.account(name)
        if acc is None:
            if self.store.account(name, include_archived=True):
                raise FolioError(f"account {name!r} is archived; restore_account({name!r}) to use it again")
            known = ", ".join(a.name for a in self.store.accounts()) or "none yet"
            raise FolioError(f"no account named {name!r} (accounts: {known}); add it first with its currency")
        return acc

    @staticmethod
    def _currency(code: str) -> str:
        cur = code.strip().upper()
        if len(cur) != 3 or not cur.isalpha():
            raise FolioError(f"{code!r} is not an ISO 4217 code such as USD, EUR or MXN")
        return cur

    def _free_name(self, name: str) -> str:
        if not name.strip():
            raise FolioError("the account needs a name")
        existing = self.store.account(name, include_archived=True)
        if existing:
            where = "archived" if existing.archived_at else "already exists"
            raise FolioError(f"account {name.strip()!r} {where}")
        return name.strip()

    # accounts
    def add_account(self, name: str, currency: str) -> dict:
        cur = self._currency(currency)
        name = self._free_name(name)
        acc = self.store.add_account(name, cur)
        return {"account": acc.name, "currency": acc.currency}

    def rename_account(self, name: str, new_name: str) -> dict:
        acc = self._account(name)
        new_name = self._free_name(new_name)
        self.store.rename_account(acc.id, new_name)
        return {"account": new_name, "was": acc.name, "currency": acc.currency}

    def set_account_currency(self, name: str, currency: str) -> dict:
        acc = self._account(name)
        cur = self._currency(currency)
        self.store.set_currency(acc.id, cur)
        return {"account": acc.name, "currency": cur, "was": acc.currency,
                "note": "used to read future screenshots and to group totals; past imports keep the currency they "
                        "were saved with and are not converted"}

    def remove_account(self, name: str) -> dict:
        acc = self._account(name)
        self.store.set_archived(acc.id, True)
        return {"account": acc.name, "status": "archived",
                "note": f"hidden from totals; its history is kept. restore_account({acc.name!r}) brings it back"}

    def restore_account(self, name: str) -> dict:
        acc = self.store.account(name, include_archived=True)
        if acc is None:
            raise FolioError(f"no account named {name!r}")
        if acc.archived_at is None:
            raise FolioError(f"account {acc.name!r} is not archived")
        self.store.set_archived(acc.id, False)
        return {"account": acc.name, "status": "active"}

    def list_accounts(self, include_archived: bool = False) -> list[dict]:
        out = []
        for a in self.store.accounts(include_archived=include_archived):
            last = self.store.latest_approved(a.id)
            row = {"account": a.name, "currency": a.currency,
                   "total": snapshot_total(last.snapshot) if last else None,
                   "as_of": last.created_at if last else None,
                   "pending_imports": len(self.store.imports(a.id, "pending"))}
            if a.archived_at is not None:
                row["archived"] = True
            out.append(row)
        return out

    # screenshots
    def list_screenshots(self) -> list[str]:
        if self.inbox is None or not self.inbox.is_dir():
            raise FolioError("no screenshot inbox folder is set (FOLIO_INBOX); pass a file path instead")
        done = {sha for i in self.store.imports() for sha in i.image_sha256.split(",")}
        files = sorted(p for p in self.inbox.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        return [str(p) for p in files if hashlib.sha256(p.read_bytes()).hexdigest() not in done]

    def _read_image(self, path: str) -> tuple[Path, bytes]:
        p = Path(path).expanduser()
        if p.suffix.lower() not in IMAGE_SUFFIXES:
            raise FolioError(f"{p.name}: only screenshots ({', '.join(sorted(IMAGE_SUFFIXES))}) are read")
        if not p.is_file():
            raise FolioError(f"{p} not found")
        data = p.read_bytes()
        if len(data) > MAX_IMAGE_BYTES:
            raise FolioError(f"{p.name} is larger than {MAX_IMAGE_BYTES // 2**20} MB")
        try:
            media_type(data)
        except ValueError as e:
            raise FolioError(f"{p.name}: {e}") from e
        return p, data

    def import_screenshot(self, account: str, image_paths: list[str] | str) -> dict:
        """One import per account state. Several paths = one long list scrolled across screens, top first."""
        acc = self._account(account)
        paths = [image_paths] if isinstance(image_paths, str) else list(image_paths)
        if not paths:
            raise FolioError("no screenshot given")
        if len(paths) > MAX_SCREENSHOTS_PER_IMPORT:
            raise FolioError(f"at most {MAX_SCREENSHOTS_PER_IMPORT} screenshots per import")
        images = [self._read_image(x) for x in paths]
        shas = [hashlib.sha256(data).hexdigest() for _, data in images]
        if len(set(shas)) < len(shas):
            raise FolioError("the same screenshot was given twice in one import")
        prev = self.store.latest_approved(acc.id)
        parts = []
        for n, (p, _) in enumerate(images, 1):
            ctx = AccountContext(account_name=acc.name, currency=acc.currency,
                                 part=n if len(images) > 1 else None, parts=len(images) if len(images) > 1 else None)
            try:
                part = self.extractor.extract(p, context=ctx).snapshot
            except Exception as e:  # nothing is saved when a read fails
                raise FolioError(f"could not read {p.name}: {e}") from e
            # only approve_import may record the user's confirmation; the model (or text on a screenshot) can't
            part.review_reasons = [r for r in part.review_reasons if r.strip().lower() != USER_CONFIRMED_ALL_LISTED]
            parts.append(part)
        snap, _ = validate.apply(merge_snapshots(parts), prev.snapshot if prev else None,
                                 expected_currency=acc.currency)
        earlier = {s for i in self.store.imports(acc.id) if i.status != "rejected" for s in i.image_sha256.split(",")}
        if earlier & set(shas):
            snap.needs_review = True
            snap.review_reasons.append("duplicate_image: a screenshot in this import was already imported for this account")
        imp = self.store.add_import(acc.id, snap, ",".join(shas))
        if self.auto_approve_clean and clean_reason(snap, prev) is None:
            self.store.set_status(imp.id, "approved", AUTO_APPROVED)
            self._backup()
            imp = self.store.get_import(imp.id)
        view = _import_view(imp, acc.name)
        view["auto_approved"] = imp.status == "approved"
        if view["auto_approved"]:
            view["undo"] = f"reject_import({imp.id}) restores the previous approved state"
        view["screenshots"] = len(images)
        view["changes_since_last_approved"] = diff(prev.snapshot if prev else None, snap)
        return view

    def pending_imports(self) -> list[dict]:
        names = {a.id: a.name for a in self.store.accounts()}
        return [_import_view(i, names[i.account_id]) for i in self.store.imports(status="pending")]

    def approve_import(self, import_id: int, user_accepted_review_reasons: bool = False,
                       user_confirmed_all_holdings_listed: bool = False) -> dict:
        imp = self._pending(import_id)
        snap = imp.snapshot
        if snap.needs_review and not user_accepted_review_reasons:
            raise FolioError("this import is flagged: show the user its review_reasons and approve with "
                             "user_accepted_review_reasons=true only if they confirm the numbers are right; "
                             "otherwise reject it and ask for a clearer screenshot")
        state = completeness(snap)
        if state.startswith("unverified") and not user_confirmed_all_holdings_listed:
            unchecked = unchecked_values(snap)
            amounts = ("" if not unchecked else
                       f" There is also no total to check the amounts against, and these have no unit price to "
                       f"recompute them, so confirm their values too: {', '.join(unchecked)}.")
            raise FolioError("no total on screen proves every holding was captured (a list cut off between two rows "
                             f"looks complete). Ask the user whether all {len(snap.positions)} holdings listed are all "
                             f"they hold in this account.{amounts} Approve with user_confirmed_all_holdings_listed=true "
                             "only if they say yes, otherwise ask for the missing screenshots")
        if user_confirmed_all_holdings_listed and state.split(":")[0] in ("unverified", "cut_off"):
            # the person, who can see the app, overrides the model's 'cut off' read; the total then comes from the rows
            snap = snap.model_copy(deep=True)
            snap.is_partial = False
            snap.review_reasons.append(USER_CONFIRMED_ALL_LISTED)
            self.store.update_snapshot(import_id, snap)
        self.store.set_status(import_id, "approved")
        self._backup()
        return {"import_id": import_id, "status": "approved", "total": snapshot_total(snap),
                "completeness": completeness(snap)}

    def reject_import(self, import_id: int, reason: str = "") -> dict:
        imp = self.store.get_import(import_id)
        if imp is not None and imp.status == "approved" and imp.note == AUTO_APPROVED:
            # undo of an auto-approval, only while it is still the account's current state
            if self.store.latest_approved(imp.account_id).id != import_id:
                raise FolioError(f"import {import_id} was auto-approved but a later import replaced it; "
                                 "reject or re-import that one instead")
        else:
            self._pending(import_id)
        self.store.set_status(import_id, "rejected", reason or None)
        return {"import_id": import_id, "status": "rejected"}

    def rollback_account(self, account: str) -> dict:
        """Undo the account's latest approved import, whoever approved it. The previous approved import becomes
        current again (or the account goes back to empty). For correcting a mistake noticed after approval."""
        acc = self._account(account)
        latest = self.store.latest_approved(acc.id)
        if latest is None:
            raise FolioError(f"{acc.name} has no approved import to roll back")
        self.store.set_status(latest.id, "rejected", "rolled back by the user")
        self._backup()
        now = self.store.latest_approved(acc.id)
        return {"account": acc.name, "rolled_back_import": latest.id,
                "total": snapshot_total(now.snapshot) if now else None,
                "as_of": now.created_at if now else None,
                "note": "the account is empty again" if now is None else "the previous approved import is current again"}

    def _pending(self, import_id: int) -> Import:
        imp = self.store.get_import(import_id)
        if imp is None:
            raise FolioError(f"no import {import_id}")
        if imp.status != "pending":
            raise FolioError(f"import {import_id} is already {imp.status}")
        return imp

    # backup and export
    def _home(self) -> Optional[Path]:
        return None if self.store.path == ":memory:" else Path(self.store.path).parent

    def _backup(self) -> None:
        try:                                     # a backup must never block an approval
            self.store.backup()
        except Exception:
            pass

    def backup_data(self) -> dict:
        path = self.store.backup()
        if path is None:
            raise FolioError("this store is in memory; there is nothing on disk to back up")
        return {"backup": str(path), "note": "a copy of the whole database; backups also run automatically on each approval"}

    def export_portfolio(self, path: Optional[str] = None) -> dict:
        """Write the whole portfolio (every account, its current holdings and its history) to a JSON file, so the
        data is portable and readable outside this tool. Computed in code from approved imports only."""
        accounts = []
        for a in self.store.accounts(include_archived=True):
            approved = self.store.imports(a.id, "approved")
            last = approved[-1] if approved else None
            history, prev = [], None
            for imp in approved:
                total = snapshot_total(imp.snapshot)
                history.append({"import_id": imp.id, "imported_at": imp.created_at, "total": total,
                                "change": None if prev is None or total is None else round(total - prev, 2)})
                prev = total if total is not None else prev
            accounts.append({
                "account": a.name, "currency": a.currency, "archived": a.archived_at is not None,
                "as_of": last.created_at if last else None,
                "total": snapshot_total(last.snapshot) if last else None,
                "completeness": completeness(last.snapshot) if last else None,
                "positions": [p.model_dump(exclude={"confidence"}) for p in last.snapshot.positions] if last else [],
                "history": history,
            })
        data = {"exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "accounts": accounts,
                "summary": self.portfolio_summary()}
        if path is not None:
            out = Path(path).expanduser()
        else:
            home = self._home()
            if home is None:
                raise FolioError("pass a file path: this store is in memory and has no folder to export into")
            out = home / "exports" / f"folio-export-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"export": str(out), "accounts": len(accounts),
                "total_by_currency": data["summary"]["total_by_currency"]}

    # questions, answered in code
    def portfolio_summary(self, base_currency: Optional[str] = None,
                          fx_rates: Optional[dict[str, float]] = None) -> dict:
        states = []
        for a in self.store.accounts():
            last = self.store.latest_approved(a.id)
            states.append(AccountState(a.name, a.currency, last.created_at if last else None,
                                       last.snapshot if last else None))
        return summary(states, base_currency, fx_rates)

    def account_history(self, account: str) -> list[dict]:
        acc = self._account(account)
        out, prev = [], None
        for imp in self.store.imports(acc.id, "approved"):
            total = snapshot_total(imp.snapshot)
            change = None if prev is None or total is None else round(total - prev, 2)
            out.append({"import_id": imp.id, "imported_at": imp.created_at, "total": total, "change": change})
            prev = total if total is not None else prev
        return out
