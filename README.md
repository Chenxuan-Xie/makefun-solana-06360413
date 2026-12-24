# Dip-in-Uptrend — Clean Hourly Solana Paper Bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Chenxuan-Xie/makefun-solana-06360413/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Chenxuan-Xie/makefun-solana-06360413/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)

A deterministic, long-only paper-trading bot for hourly Solana bars, entered
in the [make.fun bounty](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413).
Paper money only; no real funds are traded.

## Strategy

- **Dip entries:** only inside an uptrend (10h EMA above 34h EMA), when price
  stretches more than 1.1 standard deviations below its 20h mean (or RSI
  below 38) and a green confirmation bar prints. Deepest stretch ranks first.
- **Starter entries:** if no dip comes, a reduced-size position rides a clean
  uptrend instead of watching it from cash, with its own trend-break exit.
- **Exits:** dip positions leave when the stretch normalizes (z above 0.8,
  RSI above 65), at +4.5% / −4%, or on an 18h time stop; starters leave on
  trend break, +12%, or −3.5%. A cooldown follows every exit, waived only
  for a genuinely deep dip.
- **Risk:** volatility-scaled sizing (max 4 holdings), capped by max weight,
  cash, and ~1% of quoted pool depth; a falling-knife breadth check refuses
  dips while most of the universe is crashing; a 6% equity drawdown flattens
  the book and halts entries for 8 hours.

## Protocol

Speaks `agent-fun/bars-replay/v1`: reads `hello` / `batch` / `done` JSON
lines on stdin, answers each batch with one `reply` echoing its `seq` and
carrying `orders` (buys by notional, sells by qty). Pending orders are
tracked so nothing double-buys before a fill lands at the next bar's open.
No network, no lookahead, no randomness.

## Run

```sh
python3 main.py
```

Then feed it hello/batch JSON lines on stdin; replies appear on stdout.
