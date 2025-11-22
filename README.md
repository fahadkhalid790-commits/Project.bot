# Manifold MikhailTal Bot

## 1. Project Description

Manifold MikhailTal Bot is an automated trading bot for Manifold Markets that
only trades on markets created by the user **"MikhailTal"**.

The bot:
- Automatically discovers and trades on eligible markets created by "MikhailTal".
- Uses configurable strategies (default: probability deviation) to decide when
  to **BUY YES**, **BUY NO**, or **HOLD**.
- Respects risk limits defined in configuration and logs all decisions,
  trades, and errors.

## 2. Features

- Fully automated trading restricted to markets created by **"MikhailTal"**.
- Strategy engine with a default probability-deviation strategy.
- Structured `TradeDecision` objects for clear communication between
  strategies and the execution layer.
- Detailed logging of trades, strategy decisions, and errors.
- Runtime configuration via `src/config.json`.
- Graceful handling of network and Manifold API errors.
- Easily extensible: add new strategies without modifying the main bot loop.

## 3. Installation

1. **Clone the repository**

   ```bash
   git clone <repo-url>
   cd manifold-mikhailtal-bot
   ```

2. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

3. **Configure the bot**

   Edit `src/config.json` and set your real Manifold API key and any
   strategy/risk parameters you want to change.

## 4. Configuration

The bot is configured via `src/config.json`. The main fields are:

- `"api_key"` — your Manifold API key used for authenticated trading.
- `"creator_username"` — should remain `"MikhailTal"` so the bot only trades
  on that creator's markets.
- `"run_interval_seconds"` — number of seconds between each trading loop
  (fetch markets, run strategies, place trades).
- `"max_bet_size"` — global maximum stake per individual trade.
- `"per_market_max_bet"` — per-market cap for a single trade (simple
  per-market risk limit).
- `"strategy"` — strategy-specific parameters, for example:
  - `"expected_probability"` — the bot's internal belief about the fair YES
    probability.
  - `"edge_threshold"` — how far the market price must deviate from the
    expected probability before trading.
  - `"max_bet_size"` — strategy-level cap for stake per trade.
- `"logging"` — logging configuration, e.g.:
  - `"log_file"` — path to the log file (default: `logs/bot.log`).
  - `"level"` — log level such as `"INFO"` or `"DEBUG"`.

## 5. Usage

After configuring `src/config.json` and installing dependencies, start the bot
with:

```bash
python src/bot.py
```

The bot will then:
- Fetch active binary markets created by `creator_username` (default
  `"MikhailTal"`).
- Run all configured strategies on each market to produce `TradeDecision`s.
- Apply basic risk limits and, if appropriate, place **BUY YES** or **BUY NO**
  trades via the Manifold API.
- Log every decision and executed trade for later review.

## 6. Adding or Modifying Strategies

Strategies live in `src/strategy.py`.

To add a new strategy:
1. Implement a new class that follows the `BaseStrategy` protocol and exposes
   a `decide_trade(market_data: dict) -> TradeDecision` method.
2. Ensure your implementation obeys the safety rules (only trade on
   `"MikhailTal"` markets, ignore unsupported market types, respect risk
   limits passed from config).
3. Register the new strategy in the `create_default_strategies(config)`
   factory so the bot can instantiate it.

Existing strategies use the `TradeDecision` dataclass to return structured
results that `bot.py` can directly consume.

## 7. Logging

Logs are written to `logs/bot.log` (and also printed to the console) using the
standard Python `logging` module configured in `src/utils.py`.

Each log entry for a trade or decision typically includes:
- Market ID
- Chosen action (`BUY YES`, `BUY NO`, or `HOLD`)
- Amount (for trades)
- Human-readable reason from the strategy

Errors (network issues, API errors, unexpected data) are logged with stack
traces where appropriate so you can debug issues without stopping the bot.

## 8. License

This project includes a `LICENSE` file in the repository root. Refer to that
file for the full license text and terms of use.

