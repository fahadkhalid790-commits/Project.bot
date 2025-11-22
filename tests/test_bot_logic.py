import unittest
from types import SimpleNamespace

from src.bot import (
    InvalidAPIKeyError,
    validate_api_key_from_config,
    is_allowed_market,
    ensemble_decide,
    execute_decision,
)
from src.strategy import TradeDecision


class FakeAPI:
    """Minimal fake ManifoldAPI for testing execute_decision."""

    def __init__(self) -> None:
        self.calls = []

    def place_trade(self, market_id: str, outcome: str, amount: float):  # pragma: no cover - trivial
        self.calls.append((market_id, outcome, amount))
        return {"id": "fake-bet-id"}


class BotLogicTests(unittest.TestCase):
    def test_validate_api_key_allows_placeholder_in_paper_mode(self) -> None:
        key = validate_api_key_from_config("YOUR_MANIFOLD_API_KEY_HERE", paper_trading=True)
        self.assertIsNone(key)

    def test_validate_api_key_raises_in_live_mode_for_placeholder(self) -> None:
        with self.assertRaises(InvalidAPIKeyError):
            validate_api_key_from_config("YOUR_MANIFOLD_API_KEY_HERE", paper_trading=False)

    def test_is_allowed_market_filters_by_creator_and_binary(self) -> None:
        market = {
            "creatorUsername": "MikhailTal",
            "creatorId": "creator-id",
            "outcomeType": "BINARY",
        }
        self.assertTrue(is_allowed_market(market, "MikhailTal", "creator-id"))

        # Wrong creator username
        self.assertFalse(is_allowed_market(market, "OtherUser", "creator-id"))

        # Wrong creator id
        self.assertFalse(is_allowed_market(market, "MikhailTal", "other-id"))

        # Non-binary
        market_non_binary = {**market, "outcomeType": "FREE_RESPONSE"}
        self.assertFalse(is_allowed_market(market_non_binary, "MikhailTal", "creator-id"))

    def test_execute_decision_paper_trading_does_not_call_api(self) -> None:
        api = FakeAPI()
        market = {"id": "m1"}
        decision = TradeDecision(
            market_id="m1",
            action="BUY YES",
            outcome="YES",
            amount=10.0,
            reason="test",
            strategy_name="test_strategy",
        )

        # In paper mode, no real trade should be placed.
        execute_decision(api, market, decision, paper_trading=True, bot_username="TEST_BOT")
        self.assertEqual(api.calls, [])

    def test_ensemble_decide_majority_yes(self) -> None:
        market = {"id": "m1"}
        decisions = [
            TradeDecision("m1", "BUY YES", "YES", 10.0, "", "probability_deviation"),
            TradeDecision("m1", "BUY YES", "YES", 20.0, "", "momentum"),
            TradeDecision("m1", "HOLD", None, 0.0, "", "volatility"),
        ]
        result = ensemble_decide(market, decisions)
        self.assertEqual(result.action, "BUY YES")
        # Average amount of YES decisions: (10 + 20) / 2 = 15
        self.assertAlmostEqual(result.amount, 15.0)

    def test_ensemble_decide_all_hold(self) -> None:
        market = {"id": "m1"}
        decisions = [
            TradeDecision("m1", "HOLD", None, 0.0, "", "probability_deviation"),
            TradeDecision("m1", "HOLD", None, 0.0, "", "momentum"),
        ]
        result = ensemble_decide(market, decisions)
        self.assertEqual(result.action, "HOLD")


if __name__ == "main":  # pragma: no cover - manual execution helper
    unittest.main()