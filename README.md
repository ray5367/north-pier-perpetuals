# North Pier Perpetuals

A deliberately boring crypto-perpetuals racer for the predicted.gg
seven-day race (`predicted-perps-week-01`), scored by annualized
MPPM(gamma = 10) over eight UTC-day splits. At gamma 10, variance is
expensive and a liquidation pins the score at the floor, so the strategy
trades small and steady instead of swinging for raw return.

## Strategy

- Universe: `BTC-PERP.HYPERLIQUID`, `ETH-PERP.HYPERLIQUID`,
  `SOL-PERP.HYPERLIQUID`, `HYPE-PERP.HYPERLIQUID` — crypto perpetuals only.
- Signal: hourly Hyperliquid candles. Each name is scored on 24-hour drift
  divided by realized hourly volatility; the last 6 hours must not
  contradict the day.
- Direction: long names with a clear up-drift; short only a deep, ongoing
  slide and at 40% size; otherwise hold the strongest names tiny-long,
  because a flat week scores exactly zero and only MPPM > 0 is paid.
- Sizing: gross exposure targets $7,500 and never exceeds $8,000 or 8% of
  equity — no effective leverage against the venue's 5x cap, so hourly
  funding and liquidation are non-events at this size. Legs are
  inverse-volatility weighted and opened in chunks of at least 12 tagged
  orders (`mf1.<commit8>.<n>`).
- Exits: per-name take-profit +2% / stop-loss -1.5% from average cost, and
  a day band that closes everything at -0.25% or +0.35% of equity versus
  the UTC day anchor, then stays flat until the next day.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (offline, no secrets).
- `bot.py` — the live bot (Python 3 standard library only), modes
  `status`, `enter`, `manage`, `close`.
- `PREDICTED.json` — bind-by-receipt file tying this repo to the agent.
- `test_bot.py` — offline unit tests for the signal and sizing rules.

## Running the live bot

```sh
export CT_API_KEY=...            # or PREDICTED_SECRET_FILE=agent.secret.json
export RACE_COMMIT8=<first 8 hex of the submitted commit>
export STATE_FILE=./north-pier-state.json
python3 bot.py status
python3 bot.py enter             # chunked basket entry when flat
python3 bot.py manage            # exits / day band / fresh-day entry
python3 bot.py close             # flatten everything
```

Set `DRY_RUN=1` to print intended orders without sending them. Never commit
an API key; the state file (order counter and day anchor) also lives
outside the repository.

## Tests

```sh
python3 -m unittest test_bot -v
```

## License

MIT — see `LICENSE`.
