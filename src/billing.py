"""Exact micro-USD Pay-Per-Event (PPE) billing ledger with infinite-budget protection."""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, Optional

MICRO_USD_PER_USD: int = 1_000_000

EVENT_ACTOR_START: str = "actor-start"
EVENT_MACRO_API_QUERY: str = "macro-api-query"
EVENT_COUNTRY_PROFILE_EMITTED: str = "country-profile-emitted"

PPE_PRICES_MICRO_USD: Dict[str, int] = {
    EVENT_ACTOR_START: 5_000,              # $0.005
    EVENT_MACRO_API_QUERY: 6_000,          # $0.006
    EVENT_COUNTRY_PROFILE_EMITTED: 2_000,  # $0.002
}


def micro_usd_to_usd(micro_usd: int) -> float:
    """Convert integer micro-USD to exact 6-decimal USD float."""
    return round(micro_usd / MICRO_USD_PER_USD, 6)


def normalize_budget_micro_usd(max_budget_usd: Optional[float]) -> Optional[int]:
    """Normalize a USD budget cap into integer micro-USD.

    Uses ``math.isfinite()`` so Apify platform default ``float('inf')``
    (Unlimited budget) or ``NaN`` never triggers ``OverflowError``.
    """
    if max_budget_usd is None:
        return None
    try:
        numeric = float(max_budget_usd)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    if numeric < 0.0:
        raise ValueError("max_budget_usd cannot be negative")
    return int(round(numeric * MICRO_USD_PER_USD))


def get_pricing_plan_dict() -> Dict[str, Any]:
    """Return canonical PPE pricing schedule dictionary."""
    return {
        "schemaVersion": 1,
        "currency": "USD",
        "pricingModel": "PAY_PER_EVENT",
        "events": [
            {
                "eventName": EVENT_ACTOR_START,
                "title": "Actor Run Start",
                "description": "Charged once when a World Bank Macro + ECB FX Country Radar run initializes.",
                "priceUsd": 0.005,
                "priceMicroUsd": 5000,
            },
            {
                "eventName": EVENT_MACRO_API_QUERY,
                "title": "Official Macro / FX API Query",
                "description": (
                    "Charged per official unauthenticated public JSON API request executed against "
                    "World Bank (/v2/), Frankfurter ECB FX (api.frankfurter.dev / api.frankfurter.app), "
                    "or REST Countries (/v3.1/)."
                ),
                "priceUsd": 0.006,
                "priceMicroUsd": 6000,
            },
            {
                "eventName": EVENT_COUNTRY_PROFILE_EMITTED,
                "title": "Country Macro & FX Profile Emitted",
                "description": (
                    "Charged per Zero-PII scrubbed, market-sizing scored, FX-adjusted country "
                    "profile record emitted."
                ),
                "priceUsd": 0.002,
                "priceMicroUsd": 2000,
            },
        ],
    }


class BillingLedger:
    """Deterministic integer micro-USD PPE ledger with soft budget stop."""

    def __init__(
        self,
        max_budget_usd: Optional[float] = None,
        prices_micro_usd: Optional[Dict[str, int]] = None,
        charge_callback: Optional[Callable[[str, int], None]] = None,
    ) -> None:
        self._prices: Dict[str, int] = dict(prices_micro_usd or PPE_PRICES_MICRO_USD)
        self._budget_micro_usd: Optional[int] = normalize_budget_micro_usd(
            max_budget_usd
        )
        self._total_micro_usd: int = 0
        self._event_counts: Dict[str, int] = {k: 0 for k in self._prices}
        self._budget_stopped: bool = False
        self._charge_callback = charge_callback

    @property
    def is_unlimited(self) -> bool:
        return self._budget_micro_usd is None

    @property
    def budget_micro_usd(self) -> Optional[int]:
        return self._budget_micro_usd

    @property
    def total_micro_usd(self) -> int:
        return self._total_micro_usd

    @property
    def total_usd(self) -> float:
        return micro_usd_to_usd(self._total_micro_usd)

    @property
    def budget_stopped(self) -> bool:
        return self._budget_stopped

    @property
    def event_counts(self) -> Dict[str, int]:
        return dict(self._event_counts)

    def unit_price_micro_usd(self, event_name: str) -> int:
        if event_name not in self._prices:
            raise ValueError(f"Unknown PPE event: {event_name}")
        return self._prices[event_name]

    def remaining_micro_usd(self) -> Optional[int]:
        if self._budget_micro_usd is None:
            return None
        return max(0, self._budget_micro_usd - self._total_micro_usd)

    def can_afford(self, event_name: str, count: int = 1) -> bool:
        if count <= 0:
            return True
        cost = self.unit_price_micro_usd(event_name) * count
        if self._budget_micro_usd is None:
            return True
        return (self._total_micro_usd + cost) <= self._budget_micro_usd

    def charge(self, event_name: str, count: int = 1) -> bool:
        """Record a PPE event charge if within budget; otherwise trigger soft stop."""
        if count <= 0:
            return True
        cost = self.unit_price_micro_usd(event_name) * count
        if not self.can_afford(event_name, count):
            self._budget_stopped = True
            return False
        self._total_micro_usd += cost
        self._event_counts[event_name] = self._event_counts.get(event_name, 0) + count
        if self._charge_callback is not None:
            self._charge_callback(event_name, count)
        return True

    def to_dict(self) -> Dict[str, Any]:
        remaining = self.remaining_micro_usd()
        event_breakdown: Dict[str, Dict[str, Any]] = {}
        for event_name, unit_micro in self._prices.items():
            cnt = self._event_counts.get(event_name, 0)
            subtotal = cnt * unit_micro
            event_breakdown[event_name] = {
                "count": cnt,
                "unit_price_usd": micro_usd_to_usd(unit_micro),
                "unit_price_micro_usd": unit_micro,
                "subtotal_usd": micro_usd_to_usd(subtotal),
                "subtotal_micro_usd": subtotal,
            }
        return {
            "currency": "USD",
            "pricing_model": "PAY_PER_EVENT",
            "total_usd": self.total_usd,
            "total_micro_usd": self._total_micro_usd,
            "budget_unlimited": self.is_unlimited,
            "budget_cap_usd": (
                None
                if self._budget_micro_usd is None
                else micro_usd_to_usd(self._budget_micro_usd)
            ),
            "remaining_usd": None if remaining is None else micro_usd_to_usd(remaining),
            "budget_stopped": self._budget_stopped,
            "events": dict(self._event_counts),
            "event_breakdown": event_breakdown,
        }
