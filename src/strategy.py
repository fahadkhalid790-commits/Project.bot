"""Trading strategy definitions for the Manifold MikhailTal bot.

This module defines a small strategy framework plus at least one concrete
strategy implementation. The intent is that `bot.py` calls these strategies
with market data and receives structured trade decisions that can be passed
straight to the Manifold API wrapper.

Key concepts:
- BaseStrategy: abstract interface for all strategies.
- TradeDecision: structured result that indicates whether to buy YES, buy NO,
  or HOLD, and with what amount.
- ProbabilityDeviationStrategy: a simple baseline strategy that trades when
  the current market probability deviates significantly from a configured
  "expected" probability.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol


# ---------------------------------------------------------------------------
# Structured decision type
# ---------------------------------------------------------------------------


@dataclass
class TradeDecision:
    """Represents a single trade decision produced by a strategy.

    Attributes:
        market_id: Manifold market/contract ID to trade on.
        action: One of "BUY YES", "BUY NO", or "HOLD".
        outcome: "YES" or "NO" when taking a position; ``None`` when holding.
        amount: Stake size (e.g., in M$). Should be 0 for "HOLD".
        reason: Human-readable explanation for logging/debugging.
        strategy_name: Name of the strategy that produced this decision
            (e.g. "probability_deviation", "momentum", "volatility").
    """

    market_id: str
    action: str  # "BUY YES" | "BUY NO" | "HOLD"
    outcome: Optional[str]
    amount: float
    reason: str
    strategy_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Base strategy interface
# ---------------------------------------------------------------------------


class BaseStrategy(Protocol):
    """Strategy interface used by the bot.

    Any concrete strategy should implement :meth:`decide_trade`. The bot will
    pass in a single market's data (as returned by the API wrapper) and
    receive back a :class:`TradeDecision` describing what to do.
    """

    name: str

    def decide_trade(self, market_data: Dict[str, Any]) -> TradeDecision:
        """Decide how to trade on a single market.

        Implementations must always return a :class:`TradeDecision` whose
        ``action`` field is exactly one of:

        - "BUY YES"
        - "BUY NO"
        - "HOLD"

        Args:
            market_data: A dictionary of market fields from Manifold. At
                minimum, strategies will typically require ``id``,
                ``creatorUsername``, and some probability field (e.g.
                ``probability`` or ``p`` for binary markets).

        Returns:
            A :class:`TradeDecision` instance describing the action, outcome,
            amount, and reasoning.
        """


# ---------------------------------------------------------------------------
# Default probability-deviation strategy
# ---------------------------------------------------------------------------


class ProbabilityDeviationStrategy:
    """Simple default strategy based on probability deviation.

    Intuition:
        - The strategy maintains an internal belief about the "fair"
          probability of YES for each relevant market (currently a single
          constant expectation is used as a baseline for all markets).
        - If the market's current probability is *much lower* than this
          expected probability, it buys YES.
        - If the market's current probability is *much higher*, it buys NO.
        - Otherwise it holds.

    This strategy also respects basic risk limits configured via a config
    dictionary (typically loaded from ``config.json``):

        {
          "creator_username": "MikhailTal",
          "strategy": {
            "expected_probability": 0.5,
            "edge_threshold": 0.15,
            "max_bet_size": 20.0
          }
        }

    Only markets created by the configured ``creator_username`` (default
    "MikhailTal") will ever receive BUY decisions; other markets are forced
    to HOLD as an additional safety constraint.
    """

    name = "probability_deviation"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        """Initialize the strategy with optional configuration.

        Args:
            config: Configuration dictionary. Values are looked up under
                top-level keys used by the bot, but this class will only
                access the keys it cares about and fall back to sensible
                defaults when missing.
        """

        cfg = config or {}
        strategy_cfg = cfg.get("strategy", {}) or {}

        # Username whose markets we are allowed to trade on.
        self.creator_username: str = cfg.get("creator_username", "MikhailTal")

        # Our internal belief about the fair YES probability.
        self.expected_probability: float = float(
            strategy_cfg.get("expected_probability", 0.5)
        )

        # Threshold for how big the discrepancy must be before we trade.
        self.edge_threshold: float = float(strategy_cfg.get("edge_threshold", 0.15))

        # Maximum stake per trade.
        self.max_bet_size: float = float(strategy_cfg.get("max_bet_size", 20.0))

    # BaseStrategy implementation -------------------------------------------------

    def decide_trade(self, market_data: Dict[str, Any]) -> TradeDecision:  # type: ignore[override]
        """Apply the probability deviation rule to a single market.

        The method returns a :class:`TradeDecision` whose ``action`` field is
        one of "BUY YES", "BUY NO", or "HOLD". Amount is 0.0 for HOLD.

        Safety rules enforced here:
        - Only consider markets whose ``creatorUsername`` matches the
          configured creator (default "MikhailTal").
        - Ignore non-binary markets.
        - Ignore markets without a clear probability field.
        """

        market_id = str(market_data.get("id"))
        creator = market_data.get("creatorUsername")

        # Ensure we never trade on markets not created by the allowed user.
        if creator != self.creator_username:
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=f"Creator {creator!r} is not allowed (expected {self.creator_username!r})",
                strategy_name=self.name,
            )

        outcome_type = market_data.get("outcomeType")
        if outcome_type and str(outcome_type).upper() != "BINARY":
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=f"Unsupported outcomeType {outcome_type!r}; only BINARY is handled",
                strategy_name=self.name,
            )

        # Manifold often exposes binary probabilities as ``probability`` or ``p``.
        prob = market_data.get("probability")
        if prob is None:
            prob = market_data.get("p")

        try:
            market_prob = float(prob)
        except (TypeError, ValueError):
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason="Market probability missing or not numeric",
                strategy_name=self.name,
            )

        # Sanity clamp: probabilities should be between 0 and 1.
        if not (0.0 <= market_prob <= 1.0):
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=f"Market probability {market_prob} out of [0,1] range",
                strategy_name=self.name,
            )

        # Compute the deviation between our expectation and the current price.
        edge = self.expected_probability - market_prob

        if edge >= self.edge_threshold:
            # Market is underpriced relative to our belief: buy YES.
            return TradeDecision(
                market_id=market_id,
                action="BUY YES",
                outcome="YES",
                amount=self.max_bet_size,
                reason=(
                    f"Market prob {market_prob:.3f} is {edge:.3f} below expected "
                    f"{self.expected_probability:.3f}; buying YES"
                ),
                strategy_name=self.name,
            )

        if -edge >= self.edge_threshold:
            # Market is overpriced relative to our belief: buy NO.
            return TradeDecision(
                market_id=market_id,
                action="BUY NO",
                outcome="NO",
                amount=self.max_bet_size,
                reason=(
                    f"Market prob {market_prob:.3f} is {-edge:.3f} above expected "
                    f"{self.expected_probability:.3f}; buying NO"
                ),
                strategy_name=self.name,
            )

        # Otherwise the market is close enough to our expectation; hold.
        return TradeDecision(
            market_id=market_id,
            action="HOLD",
            outcome=None,
            amount=0.0,
            reason=(
                f"Market prob {market_prob:.3f} is within edge threshold "
                f"{self.edge_threshold:.3f} of expected {self.expected_probability:.3f}; holding"
            ),
            strategy_name=self.name,
        )


# ---------------------------------------------------------------------------
# Additional example strategies: momentum and volatility
# ---------------------------------------------------------------------------


class MomentumStrategy:
    """Momentum-based strategy using recent probability changes.

    This strategy looks at recent probability changes (if provided by the API)
    and trades in the direction of the prevailing move:

    - If probability has increased significantly recently, buy YES.
    - If probability has decreased significantly, buy NO.

    It only trades on binary markets created by the configured creator,
    mirroring the safety constraints of :class:`ProbabilityDeviationStrategy`.
    """

    name = "momentum"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}
        self.creator_username: str = cfg.get("creator_username", "MikhailTal")

        strategy_cfg = cfg.get("momentum_strategy", {}) or {}
        self.change_threshold: float = float(strategy_cfg.get("change_threshold", 0.1))
        self.max_bet_size: float = float(strategy_cfg.get("max_bet_size", 15.0))

    def decide_trade(self, market_data: Dict[str, Any]) -> TradeDecision:  # type: ignore[override]
        market_id = str(market_data.get("id"))
        creator = market_data.get("creatorUsername")

        if creator != self.creator_username:
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=f"Creator {creator!r} is not allowed for momentum strategy (expected {self.creator_username!r})",
                strategy_name=self.name,
            )

        outcome_type = market_data.get("outcomeType")
        if outcome_type and str(outcome_type).upper() != "BINARY":
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason="Momentum strategy only supports BINARY markets",
                strategy_name=self.name,
            )

        # Manifold markets sometimes expose recent probability deltas in a
        # ``probChanges`` object like {"day": ..., "week": ...}. We use the
        # "day" change when available.
        prob_changes = market_data.get("probChanges") or {}
        day_change = prob_changes.get("day")

        try:
            change_val = float(day_change)
        except (TypeError, ValueError):
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason="Momentum inputs missing (probChanges.day); holding",
                strategy_name=self.name,
            )

        if abs(change_val) < self.change_threshold:
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=(
                    f"Momentum change {change_val:.3f} is below threshold "
                    f"{self.change_threshold:.3f}; holding"
                ),
                strategy_name=self.name,
            )

        if change_val > 0:
            return TradeDecision(
                market_id=market_id,
                action="BUY YES",
                outcome="YES",
                amount=self.max_bet_size,
                reason=f"Probability increased by {change_val:.3f} in last day; following momentum and buying YES",
                strategy_name=self.name,
            )

        # change_val < 0
        return TradeDecision(
            market_id=market_id,
            action="BUY NO",
            outcome="NO",
            amount=self.max_bet_size,
            reason=f"Probability decreased by {change_val:.3f} in last day; following momentum and buying NO",
            strategy_name=self.name,
        )


class VolatilityStrategy:
    """Volatility-focused strategy that targets highly volatile markets.

    This strategy looks for markets where the recent absolute probability change
    is large, and takes a position in the direction of the move. The primary
    purpose is to concentrate risk on markets with large swings.

    As with other strategies, it only trades on binary markets created by the
    configured creator.
    """

    name = "volatility"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}
        self.creator_username: str = cfg.get("creator_username", "MikhailTal")

        strategy_cfg = cfg.get("volatility_strategy", {}) or {}
        self.vol_threshold: float = float(strategy_cfg.get("vol_threshold", 0.2))
        self.max_bet_size: float = float(strategy_cfg.get("max_bet_size", 25.0))

    def decide_trade(self, market_data: Dict[str, Any]) -> TradeDecision:  # type: ignore[override]
        market_id = str(market_data.get("id"))
        creator = market_data.get("creatorUsername")

        if creator != self.creator_username:
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=f"Creator {creator!r} is not allowed for volatility strategy (expected {self.creator_username!r})",
                strategy_name=self.name,
            )

        outcome_type = market_data.get("outcomeType")
        if outcome_type and str(outcome_type).upper() != "BINARY":
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason="Volatility strategy only supports BINARY markets",
                strategy_name=self.name,
            )

        prob_changes = market_data.get("probChanges") or {}
        day_change = prob_changes.get("day")

        try:
            change_val = float(day_change)
        except (TypeError, ValueError):
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason="Volatility inputs missing (probChanges.day); holding",
                strategy_name=self.name,
            )

        if abs(change_val) < self.vol_threshold:
            return TradeDecision(
                market_id=market_id,
                action="HOLD",
                outcome=None,
                amount=0.0,
                reason=(
                    f"Absolute change {abs(change_val):.3f} is below volatility "
                    f"threshold {self.vol_threshold:.3f}; holding"
                ),
                strategy_name=self.name,
            )

        if change_val > 0:
            action = "BUY YES"
            outcome = "YES"
            direction_reason = "probability increased"
        else:
            action = "BUY NO"
            outcome = "NO"
            direction_reason = "probability decreased"

        return TradeDecision(
            market_id=market_id,
            action=action,
            outcome=outcome,
            amount=self.max_bet_size,
            reason=(
                f"Market is volatile: |Δprob|={abs(change_val):.3f} >= {self.vol_threshold:.3f}; "
                f"{direction_reason}, taking %s position" % action.split()[1]
            ),
            strategy_name=self.name,
        )


# ---------------------------------------------------------------------------
# Strategy factory / hooks for advanced strategies
# ---------------------------------------------------------------------------


def create_default_strategies(config: Optional[Dict[str, Any]] = None) -> List[BaseStrategy]:
    """Create a list of default strategies based on configuration.

    This is a simple factory function that `bot.py` can call to obtain one or
    more strategies without hard-coding concrete strategy classes. Additional
    strategies (e.g., momentum-based, LLM-driven, or random) can be
    instantiated and added to the returned list in future versions.

    Args:
        config: Optional configuration dictionary, typically the same object
            returned by ``utils.load_config``.

    Returns:
        A list of :class:`BaseStrategy` instances ready to be used by the bot.
    """

    strategies: List[BaseStrategy] = []

    # Always include the baseline probability deviation strategy.
    strategies.append(ProbabilityDeviationStrategy(config=config))

    # Add example advanced strategies: momentum and volatility.
    strategies.append(MomentumStrategy(config=config))
    strategies.append(VolatilityStrategy(config=config))

    return strategies
