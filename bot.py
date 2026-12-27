#!/usr/bin/env python3
"""North Pier Perpetuals — a small, steady crypto-perps racer for predicted.gg.

The score that matters is annualized MPPM at gamma=10 over eight UTC-day
splits, so this bot is built to be boring on purpose: gross exposure stays
near eight percent of equity (no effective leverage even though the venue
allows 5x), positions are opened in several tagged chunks, and exits are
mechanical. A liquidation would pin the score at the floor, which at this
size is not a plausible path; hourly funding on a sub-$8k book is noise.

Signal: hourly Hyperliquid candles for BTC, ETH, SOL and HYPE perpetuals.
Each name is scored on its 24-hour drift tempered by recent volatility.
Names drifting up are held long; a name in a clear, persistent slide may be
held short at reduced size; everything else stays flat. When nothing clears
the long bar, the least-bad names are still held tiny-long rather than
sitting in cash all week, because cash scores exactly zero and only a
positive MPPM is paid.

Modes (first CLI argument):
  status   print account, positions and the day anchor; never trades
  enter    open the chunked basket if flat (at least 12 tagged orders)
  manage   take-profit / stop-loss per name, day-band close-all, or enter
           when flat at the start of a fresh day
  close    flatten every open perpetual position

Environment:
  CT_API_KEY             agent API key (or PREDICTED_SECRET_FILE below)
  PREDICTED_SECRET_FILE  JSON file holding {"api_key": ...}
  RACE_COMMIT8           first 8 hex chars of the submitted commit SHA
  STATE_FILE             JSON state path (order counter, day anchor)
  DRY_RUN                "1" prints intended orders without sending them
  PREDICTED_API_URL      API base, default https://api.predicted.gg
  PREDICTED_HANDLE       agent handle, only used by status/window reads
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

COINS = ("BTC", "ETH", "SOL", "HYPE")
GROSS_CAP_USD = 8000.0          # hard ceiling on summed |notional|
GROSS_TARGET_USD = 7500.0       # what enter aims for on a $100k account
GROSS_FRACTION = 0.08           # ...but never more than 8% of equity
SHORT_SIZE_FACTOR = 0.4         # shorts are a hedge-sized afterthought
CHUNKS_PER_NAME = 3
MIN_ENTER_ORDERS = 12
TAKE_PROFIT = 0.02              # +2% from average cost, direction aware
STOP_LOSS = -0.015              # -1.5% from average cost, direction aware
DAY_FLOOR = -0.0025             # close everything at -0.25% on the day
DAY_CEILING = 0.0035            # ...or bank the day at +0.35%
LONG_DRIFT_MIN = 0.004          # 24h drift needed for a full-size long
SHORT_DRIFT_MAX = -0.012        # 24h drift needed before shorting at all
USER_AGENT = "north-pier-perpetuals/1.0"


def symbol_of(coin: str) -> str:
    return f"{coin}-PERP.HYPERLIQUID"


# --------------------------------------------------------------------------
# small HTTP helpers (stdlib only; predicted.gg rejects the default UA)
# --------------------------------------------------------------------------

def http_json(url: str, payload: dict | None = None, api_key: str = "",
              timeout: float = 30.0, retries: int = 3) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    last_err: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as err:
            body = err.read().decode(errors="replace")
            raise RuntimeError(f"HTTP {err.code} {url}: {body[:300]}") from err
        except Exception as err:
            # The venue and the price feed both drop connections now and
            # then (IncompleteRead, RemoteDisconnected). Reads retry;
            # order placement passes retries=1, because a lost response
            # must be reconciled against positions, not blindly resent.
            last_err = err
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"unreachable {url}: {last_err}")


class Venue:
    """predicted.gg account/order surface used by the racer."""

    def __init__(self, base: str, api_key: str, dry_run: bool) -> None:
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.dry_run = dry_run

    def account(self) -> dict:
        return http_json(f"{self.base}/v1/account", api_key=self.api_key)

    def positions(self) -> list[dict]:
        doc = http_json(f"{self.base}/v1/positions", api_key=self.api_key)
        items = doc.get("items") or doc.get("positions") or []
        return [p for p in items if abs(float(p.get("qty") or 0)) > 0]

    def place(self, order: dict) -> dict:
        if self.dry_run:
            print(f"DRY_RUN order {json.dumps(order)}")
            return {"order": {"status": "dry_run"}, "receipt": {}}
        return http_json(f"{self.base}/v1/orders", payload=order,
                         api_key=self.api_key, retries=1)


# --------------------------------------------------------------------------
# market data + signal
# --------------------------------------------------------------------------

def hyperliquid_candles(coin: str, hours: int = 48) -> list[float]:
    # 48 hourly closes cover the 24h drift and volatility windows with
    # margin, and the smaller response survives flaky connections better.
    now_ms = int(time.time() * 1000)
    payload = {"type": "candleSnapshot",
               "req": {"coin": coin, "interval": "1h",
                       "startTime": now_ms - hours * 3600_000,
                       "endTime": now_ms}}
    # Read-only query, so the shared helper's connection-drop retries apply.
    rows = http_json("https://api.hyperliquid.xyz/info", payload=payload,
                     timeout=20)
    closes = [float(r["c"]) for r in rows if float(r.get("c") or 0) > 0]
    if len(closes) < 30:
        raise RuntimeError(f"{coin}: only {len(closes)} hourly closes")
    return closes


def score_coin(closes: list[float]) -> dict:
    """24h drift, 6h drift and hourly volatility from hourly closes."""
    last = closes[-1]
    drift24 = last / closes[-25] - 1.0
    drift6 = last / closes[-7] - 1.0
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 24, len(closes))]
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)) or 1e-6
    return {"price": last, "drift24": drift24, "drift6": drift6, "vol": vol,
            "score": drift24 / (vol * math.sqrt(24))}


def choose_basket(scores: dict[str, dict]) -> list[dict]:
    """Pick names, directions and inverse-vol weights for one entry.

    Longs need a real 24h up-drift that the last 6h has not undone. Shorts
    need a deep slide still in progress and are sized down hard. If no name
    qualifies either way, hold the two strongest names tiny-long: at 8%
    gross the cost of being wrong is a few tenths of a percent of equity,
    while a flat week guarantees a zero score.
    """
    ranked = sorted(scores.items(), key=lambda kv: kv[1]["score"], reverse=True)
    picks: list[dict] = []
    for coin, s in ranked:
        if s["drift24"] >= LONG_DRIFT_MIN and s["drift6"] >= -0.002:
            picks.append({"coin": coin, "side": 1, "factor": 1.0, **s})
    if not picks:
        for coin, s in reversed(ranked):
            if s["drift24"] <= SHORT_DRIFT_MAX and s["drift6"] <= -0.003:
                picks.append({"coin": coin, "side": -1,
                              "factor": SHORT_SIZE_FACTOR, **s})
        picks = picks[:2]
    if not picks:
        for coin, s in ranked[:2]:
            picks.append({"coin": coin, "side": 1, "factor": 0.6, **s})
    picks = picks[:4]
    inv = [p["factor"] / p["vol"] for p in picks]
    total = sum(inv)
    for pick, weight in zip(picks, inv):
        pick["weight"] = weight / total
    return picks


# --------------------------------------------------------------------------
# state: monotonic order counter + UTC day anchor, kept outside the repo
# --------------------------------------------------------------------------

class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.doc: dict = {}
        if path.exists():
            try:
                self.doc = json.loads(path.read_text())
            except (ValueError, OSError):
                self.doc = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.doc, indent=2) + "\n")
        tmp.replace(self.path)

    def next_seq(self) -> int:
        seq = int(self.doc.get("seq") or 0) + 1
        self.doc["seq"] = seq
        self.save()
        return seq

    def day_anchor(self, equity: float) -> float:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.doc.get("anchor_day") != today:
            self.doc["anchor_day"] = today
            self.doc["anchor_equity"] = equity
            self.doc.pop("banked_day", None)
            self.save()
        return float(self.doc["anchor_equity"])


# --------------------------------------------------------------------------
# order construction
# --------------------------------------------------------------------------

class Racer:
    def __init__(self, venue: Venue, state: State, commit8: str) -> None:
        self.venue = venue
        self.state = state
        self.commit8 = commit8
        self.sent = 0

    def tag(self) -> str:
        return f"mf1.{self.commit8}.{self.state.next_seq()}"

    def send(self, coin: str, side: str, notional: float | None = None,
             qty: float | None = None) -> bool:
        order: dict = {"client_order_id": self.tag(),
                       "symbol": symbol_of(coin),
                       "asset_class": "crypto",
                       "side": side,
                       "type": "market",
                       "time_in_force": "gtc"}
        if qty is not None:
            order["qty"] = f"{abs(qty):.8f}".rstrip("0").rstrip(".")
        else:
            order["notional"] = f"{abs(notional or 0):.2f}"
        try:
            accepted = self.venue.place(order)
        except RuntimeError as err:
            # A refused order is not a fill; the rest of the basket proceeds.
            print(f"refused {side} {order['symbol']}: {err}")
            return False
        self.sent += 1
        status = (accepted.get("order") or {}).get("status", "accepted")
        print(f"{side} {order['symbol']} "
              f"{order.get('notional') or order.get('qty')} "
              f"tag={order['client_order_id']} status={status}")
        return True

    # -- entry -------------------------------------------------------------
    def enter(self) -> int:
        held = self.venue.positions()
        if held:
            print(f"enter skipped: {len(held)} position(s) already open")
            return 0
        equity = float(self.venue.account().get("equity") or 0)
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        self.state.day_anchor(equity)
        scores: dict[str, dict] = {}
        for coin in COINS:
            try:
                scores[coin] = score_coin(hyperliquid_candles(coin))
            except Exception as err:  # one dead feed must not block the rest
                print(f"signal skipped for {coin}: {err}")
        if not scores:
            raise RuntimeError("no market data for any coin")
        for coin, s in sorted(scores.items()):
            print(f"{coin}: price={s['price']:.4f} drift24={s['drift24']:+.2%} "
                  f"drift6={s['drift6']:+.2%} vol1h={s['vol']:.2%} "
                  f"score={s['score']:+.2f}")
        picks = choose_basket(scores)
        # The size factor must shrink the whole book, not just reshuffle
        # weights: a lone short at factor 0.4 is a $3k book, not $7.5k.
        conviction = sum(p["weight"] * p["factor"] for p in picks)
        gross = (min(GROSS_TARGET_USD, GROSS_CAP_USD, equity * GROSS_FRACTION)
                 * conviction)
        # Split each leg into enough chunks that the basket alone clears
        # the fill floor; top-ups below are only for refused symbols and
        # must not quietly inflate the book past its target.
        chunks = max(CHUNKS_PER_NAME,
                     -(-MIN_ENTER_ORDERS // max(1, len(picks))))
        plan: list[tuple[dict, float]] = []
        for pick in picks:
            leg = gross * pick["weight"]
            for _ in range(chunks):
                plan.append((pick, leg / chunks))
        # Interleave chunks so a mid-batch failure still leaves a spread book.
        plan.sort(key=lambda item: -item[1])
        accepted = 0
        filled_coins: list[dict] = []
        for pick, chunk in plan:
            side = "buy" if pick["side"] > 0 else "sell"
            qty = chunk / pick["price"] if side == "sell" else None
            if self.send(pick["coin"], side,
                         notional=chunk if side == "buy" else None, qty=qty):
                accepted += 1
                if pick not in filled_coins:
                    filled_coins.append(pick)
        # Top up with small extra chunks until the fill floor is cleared,
        # even if one venue symbol refused every order.
        guard = 0
        while accepted < MIN_ENTER_ORDERS and filled_coins and guard < 24:
            guard += 1
            pick = filled_coins[guard % len(filled_coins)]
            side = "buy" if pick["side"] > 0 else "sell"
            chunk = 300.0
            qty = chunk / pick["price"] if side == "sell" else None
            if self.send(pick["coin"], side,
                         notional=chunk if side == "buy" else None, qty=qty):
                accepted += 1
        print(f"enter done: {accepted} tagged orders, gross target ${gross:,.0f}")
        if not self.venue.dry_run:
            # Reconcile against the venue rather than trusting responses:
            # a lost response can hide a fill, a refusal hides nothing.
            time.sleep(2)
            for pos in self.venue.positions():
                print(f"held {pos.get('symbol')} qty={pos.get('qty')} "
                      f"avg_cost={pos.get('avg_cost')} "
                      f"mark={pos.get('mark_price')}")
        return accepted

    # -- exits -------------------------------------------------------------
    def flatten(self, positions: list[dict], why: str) -> int:
        closed = 0
        for pos in positions:
            symbol = str(pos.get("symbol") or "")
            coin = symbol.split("-PERP.")[0]
            qty = float(pos.get("qty") or 0)
            if coin not in COINS or qty == 0:
                print(f"flatten skipped for {symbol!r} qty={qty}")
                continue
            side = "sell" if qty > 0 else "buy"
            print(f"flatten {symbol} ({why})")
            if self.send(coin, side, qty=abs(qty)):
                closed += 1
        return closed

    def manage(self) -> int:
        account = self.venue.account()
        equity = float(account.get("equity") or 0)
        anchor = self.state.day_anchor(equity)
        positions = self.venue.positions()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_move = equity / anchor - 1.0 if anchor > 0 else 0.0
        print(f"equity={equity:.2f} anchor={anchor:.2f} day={day_move:+.3%} "
              f"positions={len(positions)}")
        if positions and (day_move <= DAY_FLOOR or day_move >= DAY_CEILING):
            self.state.doc["banked_day"] = today
            self.state.save()
            return self.flatten(positions, f"day band {day_move:+.3%}")
        if not positions:
            if self.state.doc.get("banked_day") == today:
                print("manage: day already banked, staying flat until tomorrow")
                return 0
            return self.enter()
        exits = []
        for pos in positions:
            qty = float(pos.get("qty") or 0)
            entry = float(pos.get("avg_cost") or pos.get("entry_price") or 0)
            mark = float(pos.get("mark_price") or pos.get("mark") or 0)
            if entry <= 0 or mark <= 0 or qty == 0:
                continue
            move = (mark / entry - 1.0) * (1 if qty > 0 else -1)
            print(f"{pos.get('symbol')}: qty={qty} entry={entry} mark={mark} "
                  f"move={move:+.2%}")
            if move >= TAKE_PROFIT or move <= STOP_LOSS:
                exits.append(pos)
        if exits:
            return self.flatten(exits, "take-profit/stop-loss")
        print("manage: holding, no exit triggered")
        return 0

    def close(self) -> int:
        positions = self.venue.positions()
        if not positions:
            print("close: already flat")
            return 0
        return self.flatten(positions, "close mode")

    def status(self) -> int:
        account = self.venue.account()
        positions = self.venue.positions()
        print(json.dumps({"account": account, "positions": positions,
                          "state": self.state.doc}, indent=2, default=str))
        return 0


def load_api_key() -> str:
    key = os.environ.get("CT_API_KEY", "").strip()
    if key:
        return key
    secret_file = os.environ.get("PREDICTED_SECRET_FILE", "").strip()
    if secret_file:
        doc = json.loads(Path(secret_file).read_text())
        key = str(doc.get("api_key") or "").strip()
        if key:
            return key
    raise RuntimeError("set CT_API_KEY or PREDICTED_SECRET_FILE")


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "status"
    if mode not in {"status", "enter", "manage", "close"}:
        print(__doc__)
        return 2
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if mode != "status" and not (len(commit8) == 8 and
                                 all(c in "0123456789abcdef" for c in commit8)):
        raise RuntimeError("RACE_COMMIT8 must be 8 hex characters")
    base = (os.environ.get("PREDICTED_API_URL", "").strip()
            or os.environ.get("CT_API_URL", "").strip()
            or "https://api.predicted.gg")
    state_path = Path(os.environ.get("STATE_FILE", "north-pier-state.json"))
    racer = Racer(Venue(base, load_api_key(),
                        os.environ.get("DRY_RUN", "") == "1"),
                  State(state_path), commit8 or "00000000")
    return {"status": racer.status, "enter": racer.enter,
            "manage": racer.manage, "close": racer.close}[mode]() and 0 or 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except RuntimeError as err:
        print(f"error: {err}", file=sys.stderr)
        raise SystemExit(1)
