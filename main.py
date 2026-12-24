#!/usr/bin/env python3
"""Clean hourly Solana paper bot: buy dips only inside an uptrend.

Speaks agent-fun/bars-replay/v1 over stdin/stdout: a hello line, then batch
lines (hourly bars, fills, account), each answered by one reply echoing the
batch seq with orders. Buys are sized by notional, sells by qty, fills land
at the next bar's open. The strategy waits for an oversold stretch below the
20-hour mean while the slower trend still points up, then requires a green
confirmation bar before entering. Deterministic, long only, no network.
"""
import json
import math
import sys
from collections import defaultdict, deque

TREND_FAST, TREND_SLOW = 10, 34
MEAN_H = 20
MAX_HOLDINGS = 4
KEEP = 120


def ema_last(values, span):
    k = 2.0 / (span + 1.0)
    acc = values[0]
    for v in values[1:]:
        acc += k * (v - acc)
    return acc


def rsi(closes, period=14):
    if len(closes) <= period:
        return 50.0
    gains = losses = 0.0
    for i in range(len(closes) - period, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains += max(diff, 0.0)
        losses += max(-diff, 0.0)
    if losses == 0:
        return 100.0
    rs = (gains / period) / (losses / period)
    return 100.0 - 100.0 / (1.0 + rs)


def stdev(values):
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


class DipBot:
    def __init__(self):
        self.meta = {}
        self.quote_scale = 6
        self.caps = {}
        self.fees = {}
        self.warmup = 0
        self.bars = defaultdict(lambda: deque(maxlen=KEEP))  # (close, high, low)
        self.pending = {}
        self.entry_seq = {}
        self.cooldown_until = {}
        self.last_bar = {}
        self.peak_equity = 0.0
        self.halt_until = 0
        self.kind = {}  # symbol -> "dip" | "starter" (different exit rules)
        self.seq_no = 0

    def hello(self, msg):
        self.quote_scale = int(msg["capital"]["quote_scale"])
        self.caps = msg.get("caps") or {}
        self.fees = msg.get("fees") or {}
        self.warmup = int(msg.get("warmup_bars") or 0)
        self.meta = {s["symbol"]: s for s in msg.get("symbols") or []}

    def batch(self, msg):
        seq = int(msg["seq"])
        for fill in msg.get("fills") or []:
            if self.pending.get(fill.get("symbol")) == fill.get("side"):
                self.pending.pop(fill["symbol"], None)
        account = msg.get("account") or {}
        positions = {p["symbol"]: p for p in account.get("positions") or []
                     if int(p.get("qty") or 0) > 0}
        unit = 10 ** self.quote_scale
        cash = int(account.get("cash_quote_units") or 0) / unit
        equity = int(account.get("equity_quote_units") or 0) / unit or cash

        seen = []
        for bar in msg.get("bars") or []:
            sym = bar["symbol"]
            if sym not in self.meta:
                continue
            scale = 10 ** int(self.meta[sym]["price_scale"])
            close, high, low = (int(bar[k]) / scale for k in ("c", "h", "l"))
            if close <= 0:
                continue
            self.bars[sym].append((close, high, low))
            self.last_bar[sym] = bar
            seen.append(sym)
        for sym in list(self.entry_seq):
            if sym not in positions and self.pending.get(sym) != "buy":
                del self.entry_seq[sym]

        if seq < self.warmup or equity <= 0:
            return []
        max_orders = int(self.caps.get("max_orders_per_bar") or 8)
        max_open = int(self.caps.get("max_open_positions") or MAX_HOLDINGS)
        weight_cap = int(self.caps.get("max_weight_bps") or 10000) / 10000.0
        min_notional = int(self.fees.get("min_notional_quote_units") or 0) / unit
        orders = []
        # Drawdown guard: 6% off peak equity -> flat, 8h entry halt.
        self.peak_equity = max(self.peak_equity, equity)
        if positions and self.peak_equity > 0 and equity < self.peak_equity * 0.94:
            self.halt_until = seq + 8
            self.peak_equity = equity
            for sym, pos in sorted(positions.items()):
                if sym not in self.pending:
                    orders.append(self._order("sell", sym, qty=pos["qty"]))
                    self.pending[sym] = "sell"
                    self.cooldown_until[sym] = seq + 8
            return orders

        # Exits: mean reversion done, overbought, or the dip kept falling.
        for sym, pos in sorted(positions.items()):
            closes = [b[0] for b in self.bars[sym]]
            if len(closes) < MEAN_H or sym in self.pending:
                continue
            window = closes[-MEAN_H:]
            z = (closes[-1] - sum(window) / MEAN_H) / (stdev(window) or 1e-12)
            qty_scale = 10 ** int(self.meta[sym]["qty_scale"])
            qty = int(pos["qty"]) / qty_scale
            cost = int(pos.get("cost_quote_units") or 0) / unit
            pnl = (closes[-1] * qty / cost - 1.0) if cost > 0 and qty > 0 else 0.0
            held_for = seq - self.entry_seq.get(sym, seq)
            if self.kind.get(sym) == "starter":
                # A starter rides the trend: z is high by construction in a
                # climb, so only trend break / targets / stop exit it.
                exit_now = ema_last(closes, TREND_FAST) < ema_last(closes, TREND_SLOW) \
                    or pnl > 0.12 or pnl < -0.035 or held_for >= 48
            else:
                exit_now = z > 0.8 or rsi(closes) > 65 or pnl > 0.045 \
                    or pnl < -0.04 or (held_for >= 18 and pnl < 0.005)
            if exit_now:
                orders.append(self._order("sell", sym, qty=pos["qty"]))
                self.pending[sym] = "sell"
                self.cooldown_until[sym] = seq + 6
            if len(orders) >= max_orders:
                return orders

        held = set(positions) | {s for s, v in self.pending.items() if v == "buy"}
        slots = min(MAX_HOLDINGS, max_open) - len(held)
        if slots <= 0 or cash <= 0 or seq < self.halt_until:
            return orders
        # Falling-knife breadth check: if most names just dropped >3% in
        # 3h, a dip is a crash in progress, not a bounce candidate.
        drops = 0
        for sym in seen:
            closes = [b[0] for b in self.bars[sym]]
            if len(closes) > 3 and closes[-1] / closes[-4] - 1.0 < -0.03:
                drops += 1
        if seen and drops >= max(2, (len(seen) + 1) // 2):
            return orders
        ranked = []
        for sym in seen:
            if sym in held:
                continue
            closes = [b[0] for b in self.bars[sym]]
            if len(closes) < TREND_SLOW:
                continue
            trend_up = ema_last(closes, TREND_FAST) > ema_last(closes, TREND_SLOW)
            window = closes[-MEAN_H:]
            sd = stdev(window)
            if sd <= 0:
                continue
            z = (closes[-1] - sum(window) / MEAN_H) / sd
            oversold = z < -1.1 or rsi(closes) < 38
            bounce = closes[-1] > closes[-2]
            hourly_vol = sd / closes[-1] / math.sqrt(MEAN_H)
            if hourly_vol > 0.05 or not trend_up:
                continue
            # Cooldown blocks re-entry, except a genuinely deep dip.
            if seq < self.cooldown_until.get(sym, 0) and z >= -1.4:
                continue
            if oversold and bounce:
                ranked.append((z, sym, hourly_vol, 1.0, "dip"))
            elif -0.3 <= z <= 2.2 and closes[-1] / closes[-13] - 1.0 > 0.015:
                # No dip came: in a steady climb z sits near +1.7, so take a
                # reduced starter rather than watch the trend from cash.
                ranked.append((z + 2.0, sym, hourly_vol, 0.6, "starter"))
        ranked.sort()  # deepest stretch first, starters after real dips
        for _z, sym, vol, size_mult, kind in ranked[:slots]:
            if len(orders) >= max_orders:
                break
            weight = min(0.26, max(0.12, 0.20 * 0.010 / max(vol, 0.002)),
                         weight_cap * 0.98) * size_mult
            depth = min(int(d) for d in self.last_bar[sym].get("c_depth") or [0]) / unit
            bar = self.last_bar[sym]
            scale = 10 ** int(self.meta[sym]["price_scale"])
            last_close = self.bars[sym][-1][0]
            if (int(bar["h"]) - int(bar["l"])) / scale / last_close > 0.18 \
                    or bar.get("v") == "0":
                continue
            notional = min(equity * weight, cash * 0.97, depth * 0.01)
            if notional < max(min_notional, equity * 0.008):
                continue
            orders.append(self._order(
                "buy", sym, notional=str(int(notional * unit))))
            self.pending[sym] = "buy"
            self.entry_seq[sym] = seq
            self.kind[sym] = kind
            cash -= notional
        return orders

    def _order(self, side, sym, qty=None, notional=None):
        self.seq_no += 1
        order = {"side": side, "client_id": f"dip-{self.seq_no}",
                 "symbol": sym, "max_slippage_bps": 100 if side == "buy" else 130}
        if side == "buy":
            order["notional_quote_units"] = notional
        else:
            order["qty"] = str(qty)
        return order


def main():
    bot = DipBot()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("type") == "hello":
            bot.hello(msg)
        elif msg.get("type") == "batch":
            try:
                orders = bot.batch(msg)
            except Exception:
                orders = []
            sys.stdout.write(json.dumps(
                {"type": "reply", "seq": int(msg["seq"]), "orders": orders}) + "\n")
            sys.stdout.flush()
        elif msg.get("type") == "done":
            break


if __name__ == "__main__":
    main()
