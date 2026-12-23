"""Local SQLite store: accounts and their screenshot imports.

An import is saved as 'pending' and only changes the portfolio once a person approves it. Approved imports are the
account's history; the latest one is its current state. The database lives outside the repo (FOLIO_HOME, default
~/.folio) because it holds real balances.
"""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .schema import Snapshot


def folio_home() -> Path:
    return Path(os.environ.get("FOLIO_HOME") or Path.home() / ".folio")


@dataclass
class Account:
    id: int
    name: str
    currency: str
    archived_at: Optional[str] = None


@dataclass
class Import:
    id: int
    account_id: int
    created_at: str
    status: str            # pending | approved | rejected
    snapshot: Snapshot
    image_sha256: str
    note: Optional[str] = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, currency TEXT NOT NULL, created_at TEXT NOT NULL,
  archived_at TEXT);
CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id), created_at TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'rejected')),
  snapshot TEXT NOT NULL, image_sha256 TEXT NOT NULL, note TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        # a database created before archiving existed has no archived_at column; add it
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(accounts)")}
        if "archived_at" not in cols:
            with self.db:
                self.db.execute("ALTER TABLE accounts ADD COLUMN archived_at TEXT")

    @staticmethod
    def _acc(r: sqlite3.Row) -> Account:
        return Account(r["id"], r["name"], r["currency"], r["archived_at"])

    # accounts
    def add_account(self, name: str, currency: str) -> Account:
        with self.db:
            cur = self.db.execute("INSERT INTO accounts (name, currency, created_at) VALUES (?, ?, ?)",
                                  (name.strip(), currency.upper(), _now()))
        return Account(cur.lastrowid, name.strip(), currency.upper())

    def account(self, name: str, include_archived: bool = False) -> Optional[Account]:
        r = self.db.execute("SELECT * FROM accounts WHERE name = ?", (name.strip(),)).fetchone()
        if r is None or (r["archived_at"] is not None and not include_archived):
            return None
        return self._acc(r)

    def accounts(self, include_archived: bool = False) -> list[Account]:
        q = "SELECT * FROM accounts" + ("" if include_archived else " WHERE archived_at IS NULL") + " ORDER BY name"
        return [self._acc(r) for r in self.db.execute(q)]

    def rename_account(self, account_id: int, new_name: str) -> None:
        with self.db:
            self.db.execute("UPDATE accounts SET name = ? WHERE id = ?", (new_name.strip(), account_id))

    def set_currency(self, account_id: int, currency: str) -> None:
        with self.db:
            self.db.execute("UPDATE accounts SET currency = ? WHERE id = ?", (currency.upper(), account_id))

    def set_archived(self, account_id: int, archived: bool) -> None:
        with self.db:
            self.db.execute("UPDATE accounts SET archived_at = ? WHERE id = ?",
                            (_now() if archived else None, account_id))

    # imports
    def _imp(self, r: sqlite3.Row) -> Import:
        return Import(r["id"], r["account_id"], r["created_at"], r["status"],
                      Snapshot.model_validate_json(r["snapshot"]), r["image_sha256"], r["note"])

    def add_import(self, account_id: int, snapshot: Snapshot, image_sha256: str) -> Import:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO imports (account_id, created_at, status, snapshot, image_sha256) VALUES (?, ?, 'pending', ?, ?)",
                (account_id, _now(), snapshot.model_dump_json(), image_sha256))
        return self.get_import(cur.lastrowid)

    def get_import(self, import_id: int) -> Optional[Import]:
        r = self.db.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
        return self._imp(r) if r else None

    def update_snapshot(self, import_id: int, snapshot: Snapshot) -> None:
        with self.db:
            self.db.execute("UPDATE imports SET snapshot = ? WHERE id = ?", (snapshot.model_dump_json(), import_id))

    def set_status(self, import_id: int, status: str, note: Optional[str] = None) -> None:
        with self.db:
            self.db.execute("UPDATE imports SET status = ?, note = ? WHERE id = ?", (status, note, import_id))

    def imports(self, account_id: Optional[int] = None, status: Optional[str] = None) -> list[Import]:
        q, args = "SELECT * FROM imports WHERE 1=1", []
        if account_id is not None:
            q += " AND account_id = ?"; args.append(account_id)
        if status is not None:
            q += " AND status = ?"; args.append(status)
        return [self._imp(r) for r in self.db.execute(q + " ORDER BY id", args)]

    def latest_approved(self, account_id: int) -> Optional[Import]:
        r = self.db.execute("SELECT * FROM imports WHERE account_id = ? AND status = 'approved' ORDER BY id DESC LIMIT 1",
                            (account_id,)).fetchone()
        return self._imp(r) if r else None

    # backups
    def backup(self, dest_dir: Optional[Path | str] = None, keep: int = 20) -> Optional[Path]:
        """Copy the database to a timestamped file using SQLite's online backup, so it is safe while the server
        runs. Keeps the newest `keep` copies in <db folder>/backups (or dest_dir). Returns None for an in-memory db."""
        if self.path == ":memory:":
            return None
        stem = Path(self.path).stem
        dest = Path(dest_dir) if dest_dir else Path(self.path).parent / "backups"
        dest.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out = dest / f"{stem}-{stamp}.db"
        n = 0
        while out.exists():                       # more than one backup in the same second
            n += 1
            out = dest / f"{stem}-{stamp}-{n}.db"
        with sqlite3.connect(out) as target:
            self.db.backup(target)
        for old in sorted(dest.glob(f"{stem}-*.db"))[:-keep] if keep > 0 else []:
            old.unlink()
        return out
