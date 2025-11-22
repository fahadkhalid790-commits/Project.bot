"""General helper functions for the Manifold MikhailTal bot.

This module provides small, reusable utilities that are imported by
`bot.py`, `strategy.py`, and other modules, including:

- Logging setup (console + file in `../logs`).
- Sleep/backoff helpers for retry logic.
- Simple profit/loss aggregation helpers.
- Configuration loader for `config.json`.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# ---------------------------------------------------------------------------
# Paths and constants
# ---------------------------------------------------------------------------

# Resolve project root as the parent directory of this file's directory.
_SRC_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SRC_DIR.parent
_LOGS_DIR = _PROJECT_ROOT / "logs"
_DEFAULT_CONFIG_PATH = _SRC_DIR / "config.json"

# Internal flag to avoid configuring logging multiple times.
_LOGGING_CONFIGURED = False


# ---------------------------------------------------------------------------
# Logging helpers
# ---------------------------------------------------------------------------

def ensure_directory(path: Path) -> None:
    """Create the directory at *path* if it does not already exist.

    Args:
        path: Directory path to create.

    This is safe to call repeatedly; it does nothing if the directory already
    exists.
    """

    path.mkdir(parents=True, exist_ok=True)


def setup_logging(level: str = "INFO") -> None:
    """Configure application-wide logging.

    Logging is sent to both the console (stdout) and a rotating log file under
    `../logs/bot.log` relative to this module.

    Args:
        level: Logging level name such as "DEBUG", "INFO", or "WARNING".

    This function is idempotent: calling it multiple times will not re-add
    handlers or duplicate log messages.
    """

    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return

    ensure_directory(_LOGS_DIR)

    log_level = getattr(logging, level.upper(), logging.INFO)

    logger = logging.getLogger()
    logger.setLevel(log_level)

    # Common formatter for all handlers.
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler for immediate feedback.
    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # Rotating file handler under logs/bot.log.
    file_path = _LOGS_DIR / "bot.log"
    file_handler = logging.handlers.RotatingFileHandler(
        filename=file_path,
        maxBytes=5 * 1024 * 1024,  # 5 MB per file
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    _LOGGING_CONFIGURED = True


def get_logger(name: Optional[str] = None) -> logging.Logger:
    """Return a logger instance, ensuring logging is configured first.

    Args:
        name: Optional logger name. If omitted, the root logger is returned.

    Returns:
        A :class:`logging.Logger` instance ready for use.
    """

    setup_logging()  # Ensure global config is applied at first use.
    return logging.getLogger(name)


# ---------------------------------------------------------------------------
# Sleep / backoff helpers
# ---------------------------------------------------------------------------

def compute_backoff_seconds(
    attempt: int,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
) -> float:
    """Compute an exponential backoff delay in seconds.

    Args:
        attempt: Zero-based attempt number. 0 is the first retry, 1 the second, etc.
        base_delay: Base delay in seconds used as ``base_delay * 2**attempt``.
        max_delay: Maximum delay in seconds to clamp the result.

    Returns:
        The number of seconds to wait before the next retry.
    """

    if attempt < 0:
        attempt = 0
    delay = base_delay * (2 ** attempt)
    return float(min(delay, max_delay))


def sleep_with_backoff(
    attempt: int,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
    logger: Optional[logging.Logger] = None,
) -> float:
    """Sleep for an exponential backoff duration based on the attempt count.

    Args:
        attempt: Zero-based attempt number. 0 is the first retry.
        base_delay: Base delay in seconds.
        max_delay: Maximum delay in seconds.
        logger: Optional logger to record the backoff decision.

    Returns:
        The number of seconds actually slept.
    """

    delay = compute_backoff_seconds(attempt, base_delay=base_delay, max_delay=max_delay)
    if logger is None:
        logger = get_logger(__name__)
    logger.warning("Backing off for %.2f seconds before retry (attempt=%d)", delay, attempt)
    time.sleep(delay)
    return delay


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def load_config(
    config_path: Optional[os.PathLike[str]] = None,
    defaults: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Load configuration from ``config.json`` into a dictionary.

    Args:
        config_path: Optional explicit path to a JSON configuration file. If
            omitted, ``src/config.json`` next to this module is used.
        defaults: Optional dictionary of default values that are merged with
            the loaded config (loaded values override defaults).

    Returns:
        A dictionary with configuration values.

    Notes:
        - If the file does not exist or contains invalid JSON, this function
          logs an error and returns ``defaults`` (or an empty dict if
          ``defaults`` is ``None``).
    """

    logger = get_logger(__name__)

    if config_path is None:
        path = _DEFAULT_CONFIG_PATH
    else:
        path = Path(config_path)

    cfg: Dict[str, Any] = dict(defaults or {})

    if not path.is_file():
        logger.error("Config file not found at %s; using defaults only", path)
        return cfg

    try:
        with path.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
            if not isinstance(loaded, dict):
                logger.error("Config file %s did not contain a JSON object; using defaults only", path)
                return cfg
            cfg.update(loaded)
    except json.JSONDecodeError as exc:
        logger.error("Failed to parse config file %s: %s; using defaults only", path, exc)
    except OSError as exc:
        logger.error("Failed to read config file %s: %s; using defaults only", path, exc)

    return cfg


# ---------------------------------------------------------------------------
# Profit / loss helpers
# ---------------------------------------------------------------------------

def compute_pnl_from_trades(trades: Iterable[Dict[str, Any]]) -> float:
    """Compute total profit/loss from a collection of trade records.

    This helper is intentionally simple and schema-agnostic. It supports two
    common patterns:

    1. Each trade dictionary has an explicit ``profit`` field.
    2. Each trade dictionary has ``payout`` and ``amount`` fields; PnL is
       computed as ``payout - amount``.

    Args:
        trades: Iterable of trade dictionaries. Each item should at least
            contain ``amount`` and either ``profit`` or ``payout``.

    Returns:
        The aggregate profit or loss (positive for profit, negative for loss).
    """

    total_pnl = 0.0
    for trade in trades:
        if "profit" in trade:
            try:
                total_pnl += float(trade.get("profit", 0.0))
                continue
            except (TypeError, ValueError):
                # Fall back to payout/amount path.
                pass

        payout = trade.get("payout")
        amount = trade.get("amount")
        try:
            payout_f = float(payout) if payout is not None else 0.0
            amount_f = float(amount) if amount is not None else 0.0
        except (TypeError, ValueError):
            # Skip malformed entries.
            continue
        total_pnl += payout_f - amount_f

    return total_pnl


# ---------------------------------------------------------------------------
# Misc helpers
# ---------------------------------------------------------------------------

def now_ms() -> int:
    """Return the current UNIX timestamp in milliseconds as an integer."""

    return int(time.time() * 1000)


def chunked(iterable: Iterable[Any], size: int) -> List[List[Any]]:
    """Split *iterable* into chunks of at most *size* elements.

    Args:
        iterable: Any iterable to be chunked.
        size: Maximum length of each chunk. Values less than 1 are treated as 1.

    Returns:
        A list of lists, where each sub-list is a chunk in original order.
    """

    if size <= 0:
        size = 1

    chunk: List[Any] = []
    chunks: List[List[Any]] = []

    for item in iterable:
        chunk.append(item)
        if len(chunk) >= size:
            chunks.append(chunk)
            chunk = []

    if chunk:
        chunks.append(chunk)

    return chunks
