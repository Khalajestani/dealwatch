"""The price search: one Claude Code run per batch of items, with web search held to the batch's shops.

Contract: `SearchClient.search_group(group, settings, today) -> GroupSearchResult`. `ClaudeSearchClient` is the real
one. Claude reports each item through the `record_item` tool, whose arguments are checked like a form: a wrong
field comes back to the model as an error to fix, and whatever was recorded is kept even if the run is cut short.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from ..domains import domain_of_url, is_valid_domain, normalize_domain
from ..models import PROMO_TYPES, UNITS
from ..settings import Settings
from .claude import CannotRun, Claude, Unavailable, WebPolicy
from .planner import PlannedGroup
from .tool import tool

log = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 600  # a batch of six items with a few searches each takes one to three minutes on the Pi

# Static, so it reads the same for every batch; what changes per batch is in the message.
SYSTEM_PROMPT = """You are Dealwatch, a price-research assistant for one household in the Netherlands.
You get a small batch of items and, per category, the shops to look in. Find each item's best current price there, then
call record_item for every item, all in one turn.

Searching (the app enforces the shops and a budget of web lookups):
- ONE WebSearch per item: brand + product + pack hints, in Dutch, ending in "aanbieding". A second one only when the
  first gave nothing usable. Search all items in the same turn.
- Open a page with WebFetch only when it changes the outcome: the offer looks at or under good_price or a target, or
  there is a promotion on an item without usual_price, and the search result alone does not prove it. An ordinary
  price needs no page.
- Ignore blogs, forums, price-history sites, and folders or bonus pages of another week than the one given.

Recording:
- Only offers you saw, with their exact URL. Never invent or guess prices, packs or promotions.
- Skip "vanaf" (from) prices, price ranges, and marketplace sellers with unrealistic prices.
- At most 3 offers per item, one per shop, cheapest per unit first. Household multi-packs only when bulk_ok is true; never pallets.
- price: what you pay in total now, in EUR (4.99). list_price: the regular ("van") price when shown.
- pack_quantity: how many of the item's unit you get (8 rolls, 1000 ml, 60 tablets; 1 for a single piece), null when
  unclear. For "1+1 gratis" or "3 voor 10": the total paid and the total quantity, promo_type multibuy.
- promo_text: the offer in a few English words ("2+1 free"), null without one. valid_until: its end date, when shown.
- seen_on: "page" when you read this price on a page you opened, else "search".
- confidence: 0.8 or more for a price read on the shop's page, 0.5 to 0.7 for a clear and current search result, under
  0.5 for anything old, unclear or of an unknown pack. evidence: the quote with price and pack, at most 120 characters.
- Nothing credible: status not_found. note: at most 12 words, only when something needs explaining.
Then reply "done"."""


class Offer(BaseModel):
    """One price seen at one shop."""

    retailer_domain: str = Field(description="Bare domain of the shop, e.g. bol.com")
    title: str = Field(description="Product title as listed")
    url: str = Field(description="URL of the listing")
    price: float = Field(description="Price you pay now for the listed pack, in EUR")
    currency: str = "EUR"
    list_price: float | None = Field(None, description="Regular price, when a discount is shown")
    pack_quantity: float | None = Field(None, description="Number of the item's unit in the pack")
    unit: str | None = Field(None, description="The item's unit, the one pack_quantity counts")
    promo_type: str = Field("none", description=", ".join(PROMO_TYPES))
    promo_text: str | None = None
    valid_until: str | None = Field(None, description="YYYY-MM-DD or null")
    seen_on: Literal["page", "search"] = "search"
    confidence: float = Field(0.5, description="0.0 to 1.0")
    evidence: str = ""

    @field_validator("retailer_domain")
    @classmethod
    def _norm_domain(cls, value: str) -> str:
        return normalize_domain(value)

    @field_validator("url")
    @classmethod
    def _web_address(cls, value: str) -> str:
        """Always a web address: it is what decides the shop, and it becomes a link on the page."""
        value = value.strip()
        if not value.lower().startswith(("http://", "https://")):
            value = "https://" + value.split("://")[-1].removeprefix("//")
        if not is_valid_domain(domain_of_url(value)):
            raise ValueError("must be the full address of the listing, starting with https://")
        return value

    @field_validator("currency")
    @classmethod
    def _norm_currency(cls, value: str) -> str:
        return (value or "EUR").strip().upper()[:10] or "EUR"

    @field_validator("unit")
    @classmethod
    def _known_unit(cls, value: str | None) -> str | None:
        value = (value or "").strip().lower() or None
        if value and value not in UNITS:
            raise ValueError(f"use the item's unit, one of {', '.join(UNITS)}")
        return value

    @field_validator("promo_type")
    @classmethod
    def _norm_promo(cls, value: str) -> str:
        value = (value or "none").strip().lower()
        return value if value in PROMO_TYPES else "none"

    @field_validator("confidence")
    @classmethod
    def _clamp_confidence(cls, value: float) -> float:
        return max(0.0, min(1.0, float(value)))

    @field_validator("pack_quantity", "list_price")
    @classmethod
    def _positive_or_none(cls, value: float | None) -> float | None:
        if value is None or value <= 0:
            return None
        return float(value)

    @property
    def valid_until_date(self) -> date | None:
        if not self.valid_until:
            return None
        try:
            return date.fromisoformat(self.valid_until.strip()[:10])
        except ValueError:
            return None


class ItemResult(BaseModel):
    item_id: int
    status: Literal["found", "not_found"] = "found"
    note: str = ""
    offers: list[Offer] = Field(default_factory=list)


@dataclass
class GroupSearchResult:
    group_index: int
    model: str
    results: list[ItemResult] = field(default_factory=list)
    lookups: list[str] = field(default_factory=list)
    tokens: int = 0
    error: str | None = None
    stop: bool = False  # nothing more can run now (plan limit, sign-in): the check stops here

    def opened(self, url: str) -> bool:
        """Whether this page was read in the run, whatever its query string or scheme."""
        return _page_key(url) in {_page_key(line[6:]) for line in self.lookups if line.startswith("page: ")}


def _page_key(url: str) -> str:
    parts = urlparse(url)
    return f"{parts.netloc.removeprefix('www.')}{parts.path}".rstrip("/").lower()


class SearchClient(Protocol):
    def search_group(self, group: PlannedGroup, settings: Settings, today: date) -> GroupSearchResult: ...


def build_user_message(group: PlannedGroup, settings: Settings, today: date) -> str:
    body = {
        "date": today.isoformat(),
        "week": today.isocalendar().week,
        "place": f"{settings.city}, {settings.country}",
        "web_lookup_budget": group.max_uses,
        "shops": group.shops,
        "items": [item.to_prompt_dict() for item in group.items],
    }
    return (
        "Find the current prices. usual_price is the item's normal price and good_price what we would call a deal, both "
        "per unit or per pack as prices_are_per says.\n\n" + json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    )


class ClaudeSearchClient:
    def __init__(self, claude: Claude) -> None:
        self.claude = claude

    def search_group(self, group: PlannedGroup, settings: Settings, today: date) -> GroupSearchResult:
        recorded: dict[int, ItemResult] = {}
        ids = {item.id for item in group.items}

        @tool
        def record_item(
            item_id: int, status: Literal["found", "not_found"], note: str = "", offers: list[Offer] | None = None
        ) -> str:
            """Record what you found for one item of the batch. Call it once per item; a second call replaces the first.

            Args:
                item_id: The item's item_id from the batch.
                status: found when at least one credible offer is recorded, else not_found.
                note: At most 12 words, only when something needs explaining.
                offers: Up to 3 offers, one per shop, cheapest per unit first. Empty for not_found.
            """
            if item_id not in ids:
                raise ValueError(f"item {item_id} is not in this batch; use one of {sorted(ids)}")
            for offer in offers or []:
                if offer.valid_until_date and offer.valid_until_date < today:
                    raise ValueError(
                        f"valid_until {offer.valid_until} is before today ({today}): leave out an offer that has ended, "
                        "or correct its date"
                    )
            recorded[item_id] = ItemResult(item_id=item_id, status=status, note=note, offers=offers or [])
            left = sorted(ids - recorded.keys())
            return f"Recorded item {item_id}. " + (f"Still to record: {left}." if left else "All recorded; finish now.")

        web = WebPolicy(allowed=group.allowed_domains, blocked=group.blocked_domains, budget=group.max_uses)
        result = GroupSearchResult(group_index=group.index, model=settings.search_model)

        def count(tokens: int) -> None:
            result.tokens = tokens

        try:
            self.claude.ask(
                build_user_message(group, settings, today),
                SYSTEM_PROMPT,
                model=settings.search_model,
                effort=settings.search_effort,
                tools=[record_item],
                web=web,
                timeout=BATCH_TIMEOUT_S,
                max_turns=group.max_uses + 2 * len(group.items) + 4,
                on_usage=count,
            )
        except CannotRun as exc:
            result.error, result.stop = str(exc), True
        except Unavailable as exc:
            result.error = str(exc)
        if result.error:
            log.warning("batch %s: %s", group.index, result.error)
        result.results = list(recorded.values())
        result.lookups = web.lookups
        return result
