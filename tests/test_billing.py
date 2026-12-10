"""Unit tests for Pay-Per-Event (PPE) billing ledger and budget protection."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from src.billing import (
    EVENT_ACTOR_START,
    EVENT_COUNTRY_PROFILE_EMITTED,
    EVENT_MACRO_API_QUERY,
    BillingLedger,
    get_pricing_plan_dict,
    normalize_budget_micro_usd,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class BillingTests(unittest.TestCase):
    def test_infinite_and_nan_budget_handling(self) -> None:
        self.assertIsNone(normalize_budget_micro_usd(None))
        self.assertIsNone(normalize_budget_micro_usd(float("inf")))
        self.assertIsNone(normalize_budget_micro_usd(float("nan")))
        ledger = BillingLedger(max_budget_usd=float("inf"))
        self.assertTrue(ledger.is_unlimited)
        self.assertTrue(ledger.charge(EVENT_ACTOR_START, 1))
        self.assertTrue(ledger.charge(EVENT_MACRO_API_QUERY, 2))
        self.assertTrue(ledger.charge(EVENT_COUNTRY_PROFILE_EMITTED, 4))
        self.assertEqual(ledger.total_micro_usd, 5_000 + 12_000 + 8_000)
        self.assertEqual(ledger.total_usd, 0.025)

    def test_finite_budget_soft_stop(self) -> None:
        ledger = BillingLedger(max_budget_usd=0.013)
        self.assertTrue(ledger.charge(EVENT_ACTOR_START, 1))              # $0.005
        self.assertTrue(ledger.charge(EVENT_MACRO_API_QUERY, 1))          # $0.006 -> $0.011
        self.assertTrue(ledger.charge(EVENT_COUNTRY_PROFILE_EMITTED, 1))  # $0.002 -> $0.013
        self.assertFalse(ledger.charge(EVENT_COUNTRY_PROFILE_EMITTED, 1))
        self.assertTrue(ledger.budget_stopped)
        self.assertEqual(ledger.remaining_micro_usd(), 0)

    def test_pay_per_event_plan_matches_ledger(self) -> None:
        plan_file = json.loads(
            (PACKAGE_ROOT / ".actor" / "pay_per_event_plan.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(plan_file, get_pricing_plan_dict())
        events = {e["eventName"]: e["priceUsd"] for e in plan_file["events"]}
        self.assertEqual(
            events,
            {
                "actor-start": 0.005,
                "macro-api-query": 0.006,
                "country-profile-emitted": 0.002,
            },
        )


if __name__ == "__main__":
    unittest.main()
