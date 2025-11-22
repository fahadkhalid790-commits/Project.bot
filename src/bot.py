"""Main orchestration logic for the Manifold MikhailTal trading bot.

This module wires together configuration loading, logging, the Manifold API
wrapper, and trading strategies into a continuous automated trading loop.
"""

from __future__ import annotations

import sys
import time
from typing import Any, Dict, List

import requests

from api import ManifoldAPI, ManifoldAPIError
from strategy import BaseStrategy, TradeDecision, create_default_strategies
from utils import (
    get_logger,
    load_config,
)


logger = get_logger(__name__)


class InvalidAPIKeyError(Exception):
    """Raised when the API key in config.json is missing or clearly invalid.

    This is treated as a configuration error; it is logged and causes a
    graceful shutdown rather than an unhandled crash.
    """


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def validate_api_key_from_config(raw_api_key: Any, paper_trading: bool) -> str | None:
    """Validate the configured API key and decide how the bot should use it.

    Behaviour:
        - In live mode (``paper_trading=False``), a missing or placeholder key
          raises :class:`InvalidAPIKeyError`.
        - In paper mode, a missing/placeholder key is allowed and we return
          ``None`` so that authenticated endpoints are not used.
    """

    placeholder = str(raw_api_key).strip().upper() in {"YOUR_MANIFOLD_API_KEY_HERE"}

    if (not raw_api_key or placeholder) and not paper_trading:
        logger.error(
            "API key in config.json (field 'api_key') is missing or invalid. "
            "Please set a valid Manifold API key before running the bot in live mode."
        )
        raise InvalidAPIKeyError("Invalid or missing API key in config.json for live trading")

    if (not raw_api_key or placeholder) and paper_trading:
        logger.warning(
            "API key is missing or placeholder, but paper_trading=True. "
            "Proceeding without authenticated endpoints; no real trades will be sent."
        )
        return None

    return str(raw_api_key)


def initialize_components() -> Dict[str, Any]:
    """Initialize config, API client, and strategies.

    Returns:
        A dictionary containing "config", "api", and "strategies", "creator_user_id",
        and "bot_username" keys.

    Raises:
        SystemExit: If critical configuration is missing or initialization fails.
    """

    # Load configuration. Defaults are minimal; individual components apply
    # their own fallbacks.
    config = load_config(defaults={
        "creator_username": "MikhailTal",
        "run_interval_seconds": 60,
        "max_bet_size": 20.0,
        "per_market_max_bet": 50.0,
        "paper_trading": True,
        "bot_username": "UNKNOWN_BOT",
    })

    creator_username = config.get("creator_username", "MikhailTal")
    paper_trading = bool(config.get("paper_trading", True))
    bot_username = str(config.get("bot_username", "UNKNOWN_BOT"))

    # API key validation is centralized in a helper for easier testing and PRs.
    raw_api_key = config.get("api_key")
    api_key = validate_api_key_from_config(raw_api_key, paper_trading)

    # Initialize API client with the (possibly None) key.
    api = ManifoldAPI(api_key=api_key)

    # Instantiate strategy objects.
    strategies: List[BaseStrategy] = create_default_strategies(config=config)

    # Resolve creator username to a stable user ID once and reuse it to
    # double-check that markets are truly created by the expected user.
    try:
        creator_user = api.get_user(creator_username)
        creator_user_id = creator_user.get("id")
    except ManifoldAPIError as exc:
        logger.error("Failed to resolve creator_username=%s to userId: %s", creator_username, exc)
        raise SystemExit(1)

    if not creator_user_id:
        logger.error(
            "User lookup for creator_username=%s did not return an 'id'; cannot continue.",
            creator_username,
        )
        raise SystemExit(1)

    logger.info(
        "Initialized bot '%s' with creator_username=%s (userId=%s), run_interval_seconds=%s, strategies=%s",
        bot_username,
        creator_username,
        creator_user_id,
        config.get("run_interval_seconds"),
        [s.name for s in strategies],
    )

    return {
        "config": config,
        "api": api,
        "strategies": strategies,
        "creator_user_id": creator_user_id,
        "bot_username": bot_username,
    }


def is_allowed_market(
    market: Dict[str, Any],
    creator_username: str,
    creator_user_id: str,
) -> bool:
    """Check whether a market is eligible for trading.

    Rules:
        - Must be created by the expected creator (both username and userId).
        - Must be a binary market.
    """

    if market.get("creatorUsername") != creator_username:
        return False

    if market.get("creatorId") != creator_user_id:
        return False

    outcome_type = market.get("outcomeType")
    if outcome_type and str(outcome_type).upper() != "BINARY":
        return False

    return True


def apply_risk_limits(
    decision: TradeDecision,
    config: Dict[str, Any],
) -> TradeDecision:
    """Clamp trade amount based on global risk limits.

    This function does **not** track historical exposure; it simply respects
    configuration-set caps such as ``max_bet_size`` and ``per_market_max_bet``.

    Args:
        decision: The original trade decision from a strategy.
        config: Bot configuration dictionary.

    Returns:
        A possibly adjusted :class:`TradeDecision`. For HOLD actions, the
        decision is returned unchanged.
    """

    if decision.action == "HOLD":
        return decision

    max_bet_size = float(config.get("max_bet_size", 20.0))
    per_market_max_bet = float(config.get("per_market_max_bet", max_bet_size))

    # For now we don't track outstanding exposure, so we just ensure this
    # single trade stays within both limits.
    allowed_amount = min(max_bet_size, per_market_max_bet)
    clamped_amount = min(decision.amount, allowed_amount)

    if clamped_amount <= 0:
        return TradeDecision(
            market_id=decision.market_id,
            action="HOLD",
            outcome=None,
            amount=0.0,
            reason=(
                f"Risk limits prevented trade: requested {decision.amount}, "
                f"allowed {allowed_amount}"
            ),
            strategy_name=decision.strategy_name,
        )

    if clamped_amount < decision.amount:
        return TradeDecision(
            market_id=decision.market_id,
            action=decision.action,
            outcome=decision.outcome,
            amount=clamped_amount,
            reason=(
                decision.reason
                + f" (amount clamped from {decision.amount} to {clamped_amount} by risk limits)"
            ),
            strategy_name=decision.strategy_name,
        )

    return decision


def execute_decision(
    api: ManifoldAPI,
    market: Dict[str, Any],
    decision: TradeDecision,
    paper_trading: bool,
    bot_username: str,
) -> None:
    """Execute a single trade decision using the Manifold API.

    For HOLD actions, this function only logs the decision.
    For BUY actions, it places a corresponding trade via :class:`ManifoldAPI`.

    Any :class:`ManifoldAPIError` is caught and logged so the main loop can
    continue safely.
    """

    market_id = decision.market_id
    strategy_name = decision.strategy_name or "unknown"

    if decision.action == "HOLD":
        logger.info(
            "[Bot: %s] HOLD: market_id=%s strategy=%s reason=%s",
            bot_username,
            market_id,
            strategy_name,
            decision.reason,
        )
        return

    # Map action to Manifold outcome side.
    if decision.action == "BUY YES":
        outcome = "YES"
    elif decision.action == "BUY NO":
        outcome = "NO"
    else:
        logger.error("Unknown decision.action %r; treating as HOLD", decision.action)
        return

    if paper_trading:
        # In paper trading mode, do not actually submit the order. Just log
        # what *would* have been done.
        logger.info(
            "[Bot: %s] PAPER TRADE: market_id=%s strategy=%s action=%s outcome=%s amount=%.2f reason=%s",
            bot_username,
            market_id,
            strategy_name,
            decision.action,
            outcome,
            decision.amount,
            decision.reason,
        )
        return

    try:
        bet = api.place_trade(
            market_id=market_id,
            outcome=outcome,
            amount=decision.amount,
        )
        logger.info(
            "[Bot: %s] TRADE EXECUTED: market_id=%s strategy=%s action=%s amount=%.2f bet_id=%s reason=%s",
            bot_username,
            market_id,
            strategy_name,
            decision.action,
            decision.amount,
            bet.get("id"),
            decision.reason,
        )
    except ManifoldAPIError as exc:
        logger.error(
            "API error while executing trade for market_id=%s action=%s amount=%.2f: %s",
            market_id,
            decision.action,
            decision.amount,
            exc,
        )
    except requests.RequestException as exc:
        logger.error(
            "Network error while executing trade for market_id=%s action=%s amount=%.2f: %s",
            market_id,
            decision.action,
            decision.amount,
            exc,
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception(
            "Unexpected error while executing trade for market_id=%s action=%s amount=%.2f: %s",
            market_id,
            decision.action,
            decision.amount,
            exc,
        )


# ---------------------------------------------------------------------------
# Ensemble decision helper
# ---------------------------------------------------------------------------


def ensemble_decide(
    market: Dict[str, Any],
    decisions: List[TradeDecision],
) -> TradeDecision:
    """Combine multiple strategy decisions into a single ensemble decision.

    The current implementation uses a simple majority vote over BUY YES/BUY NO
    actions. HOLDs do not count as votes. If there is no clear majority or no
    non-HOLD decisions, the ensemble will HOLD.
    """

    market_id = str(market.get("id"))

    if not decisions:
        return TradeDecision(
            market_id=market_id,
            action="HOLD",
            outcome=None,
            amount=0.0,
            reason="No strategy produced a decision; ensemble holding",
            strategy_name="ensemble",
        )

    yes_decisions: List[TradeDecision] = [d for d in decisions if d.action == "BUY YES"]
    no_decisions: List[TradeDecision] = [d for d in decisions if d.action == "BUY NO"]

    if not yes_decisions and not no_decisions:
        return TradeDecision(
            market_id=market_id,
            action="HOLD",
            outcome=None,
            amount=0.0,
            reason="All strategies chose HOLD; ensemble holding",
            strategy_name="ensemble",
        )

    yes_votes = len(yes_decisions)
    no_votes = len(no_decisions)

    # Build a compact summary of individual strategy actions for logging.
    parts = [
        f"{d.strategy_name or 'unknown'}={d.action}" for d in decisions
    ]
    votes_summary = ", ".join(parts)

    if yes_votes > no_votes:
        avg_amount = sum(d.amount for d in yes_decisions) / max(1, yes_votes)
        return TradeDecision(
            market_id=market_id,
            action="BUY YES",
            outcome="YES",
            amount=avg_amount,
            reason=(
                f"Ensemble chose BUY YES (yes_votes={yes_votes}, no_votes={no_votes}); "
                f"strategy votes: {votes_summary}"
            ),
            strategy_name="ensemble",
        )

    if no_votes > yes_votes:
        avg_amount = sum(d.amount for d in no_decisions) / max(1, no_votes)
        return TradeDecision(
            market_id=market_id,
            action="BUY NO",
            outcome="NO",
            amount=avg_amount,
            reason=(
                f"Ensemble chose BUY NO (yes_votes={yes_votes}, no_votes={no_votes}); "
                f"strategy votes: {votes_summary}"
            ),
            strategy_name="ensemble",
        )

    # Tie or conflicting signals -> HOLD.
    return TradeDecision(
        market_id=market_id,
        action="HOLD",
        outcome=None,
        amount=0.0,
        reason=(
            f"Ensemble found no clear majority (yes_votes={yes_votes}, "
            f"no_votes={no_votes}); strategy votes: {votes_summary}; holding"
        ),
        strategy_name="ensemble",
    )


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------


def run_forever() -> None:
    """Run the bot's main trading loop indefinitely.

    The loop structure is:
        1. Fetch active markets created by the configured user (default: "MikhailTal").
        2. For each market, run all strategies to obtain :class:`TradeDecision`s.
        3. Apply risk limits and execute any BUY YES/BUY NO trades.
        4. Log outcomes and errors.
        5. Sleep for a configured interval before repeating.
    """

    try:
        components = initialize_components()
    except InvalidAPIKeyError as exc:
        # Configuration problem: log a clear error and exit cleanly without
        # an unhandled stack trace.
        logger.error("Configuration error during initialization: %s", exc)
        return
    except SystemExit:
        # Initialization already logged the reason for exit.
        raise
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Unexpected error during initialization: %s", exc)
        raise SystemExit(1)

    config: Dict[str, Any] = components["config"]
    api: ManifoldAPI = components["api"]
    strategies: List[BaseStrategy] = components["strategies"]
    creator_user_id: str = components["creator_user_id"]
    bot_username: str = components["bot_username"]

    creator_username = config.get("creator_username", "MikhailTal")
    run_interval_seconds = float(config.get("run_interval_seconds", 60))
    paper_trading = bool(config.get("paper_trading", False))

    logger.info(
        "Starting main loop for bot '%s'; polling every %.1f seconds (paper_trading=%s) for creator %s (userId=%s)",
        bot_username,
        run_interval_seconds,
        paper_trading,
        creator_username,
        creator_user_id,
    )

    while True:
        loop_start = time.time()

        # ------------------------------------------------------------------
        # Step 1: fetch markets with robust error handling.
        # ------------------------------------------------------------------
        try:
            markets = api.get_active_markets_by_creator(creator_username)
        except ManifoldAPIError as exc:
            logger.error(
                "API error while fetching markets for creator %s: %s",
                creator_username,
                exc,
            )
            markets = []
        except requests.RequestException as exc:
            logger.error(
                "Network error while fetching markets for creator %s: %s",
                creator_username,
                exc,
            )
            markets = []
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception(
                "Unexpected error while fetching markets for creator %s: %s",
                creator_username,
                exc,
            )
            markets = []

        # ------------------------------------------------------------------
        # Step 2: process markets and run strategies.
        # ------------------------------------------------------------------
        try:
            logger.info(
                "Fetched %d active markets for creator %s",
                len(markets),
                creator_username,
            )

            for market in markets:
                market_id = str(market.get("id"))

                # Enforce creator constraints *before* any strategy logic runs,
                # using both creatorUsername and creatorId for safety.
                if not is_allowed_market(market, creator_username, creator_user_id):
                    logger.debug(
                        "Skipping ineligible market_id=%s (creatorUsername=%s, creatorId=%s, outcomeType=%s)",
                        market_id,
                        market.get("creatorUsername"),
                        market.get("creatorId"),
                        market.get("outcomeType"),
                    )
                    continue

                # Collect decisions from all strategies for this market.
                strategy_decisions: List[TradeDecision] = []

                for strategy in strategies:
                    try:
                        decision = strategy.decide_trade(market)
                    except Exception as exc:  # pragma: no cover - defensive
                        logger.exception(
                            "Strategy %s raised an exception for market_id=%s: %s",
                            getattr(strategy, "name", type(strategy).__name__),
                            market_id,
                            exc,
                        )
                        continue

                    # Ensure strategy_name is set for logging/ensemble.
                    if not getattr(decision, "strategy_name", None):
                        decision.strategy_name = getattr(strategy, "name", None)

                    strategy_decisions.append(decision)

                # Combine the per-strategy decisions into a single ensemble
                # decision, then apply risk limits and execute.
                ensemble_decision = ensemble_decide(market, strategy_decisions)
                adjusted_decision = apply_risk_limits(ensemble_decision, config)
                execute_decision(api, market, adjusted_decision, paper_trading, bot_username)

        except ManifoldAPIError as exc:
            logger.error("Top-level ManifoldAPIError while processing markets: %s", exc)
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Unexpected error in main loop while processing markets: %s", exc)

        # Sleep until the next cycle, accounting for time already spent.
        elapsed = time.time() - loop_start
        sleep_for = max(0.0, run_interval_seconds - elapsed)
        logger.info("Main loop cycle complete; sleeping for %.2f seconds", sleep_for)
        time.sleep(sleep_for)


if __name__ == "__main__":
    try:
        run_forever()
    except KeyboardInterrupt:
        logger.info("Received KeyboardInterrupt; shutting down bot gracefully.")
        sys.exit(0)
