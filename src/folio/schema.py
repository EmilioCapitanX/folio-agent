"""Data contracts shared by the extractor, validators, evals and (later) the PWA endpoint.

v1 scope: one display currency per account.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class Position(BaseModel):
    name: str = Field(description="Asset or account-line name as displayed (may be truncated on screen).")
    ticker: Optional[str] = Field(default=None, description="Ticker or crypto symbol if shown, uppercase.")
    quantity: Optional[float] = Field(default=None, description="Units held as a plain number; null if not shown.")
    price: Optional[float] = Field(default=None, description="Unit price as a plain number; null if not shown.")
    value: Optional[float] = Field(default=None, description="Position value as a plain number; null if not shown.")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Your confidence in this row, 0 to 1.")


class Snapshot(BaseModel):
    """State of ONE account as shown on ONE screenshot."""

    account_name: Optional[str] = Field(default=None, description="Brand/app/account name shown in the header.")
    currency: Optional[str] = Field(default=None, description="ISO 4217 code of the display currency (EUR, USD, MXN...).")
    currency_symbol: Optional[str] = Field(
        default=None,
        description="The currency symbol or code exactly as printed next to the amounts (e.g. '$', 'US$', '€', 'MXN'); "
                    "null if none is shown. Copy it, do not interpret it.")
    displayed_total: Optional[float] = Field(default=None, description="Total balance shown on screen; null if hidden/masked.")
    positions: list[Position] = Field(default_factory=list, description="Only rows that are fully visible.")
    is_partial: bool = Field(default=False, description="True if the list is cut off or scrolled so rows are missing.")
    needs_review: bool = Field(default=False, description="True if a human should confirm before this is saved.")
    review_reasons: list[str] = Field(default_factory=list)


class AccountContext(BaseModel):
    """What the user has told the app about an account, sent alongside each screenshot of it.

    The currency of an account doesn't change, so asking the model to infer it from every screenshot (where '$' is
    ambiguous) costs a manual confirmation each time. The setting resolves the ambiguity; an explicit, different
    currency on screen still wins and is flagged."""

    account_name: Optional[str] = None
    currency: str = Field(description="ISO 4217 code the user set for this account.")
    part: Optional[int] = Field(default=None, description="With parts: this is screenshot `part` of `parts` of one "
                                "scrolled list, merged in code afterwards (merge.py).")
    parts: Optional[int] = None


class Transaction(BaseModel):
    """A change reported in text, e.g. 'bought 5 shares of VOO at 480'. Used from the text-update step onward."""

    account: str
    action: Literal["buy", "sell", "deposit", "withdraw"]
    asset: str
    quantity: float
    price: Optional[float] = None
    currency: Optional[str] = None
    date: Optional[str] = Field(default=None, description="ISO date if stated.")
