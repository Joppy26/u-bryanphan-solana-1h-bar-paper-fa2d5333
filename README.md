# Tidegate: Solana 1H Bar Paper Bot

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Joppy26/u-bryanphan-solana-1h-bar-paper-fa2d5333/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/Joppy26/u-bryanphan-solana-1h-bar-paper-fa2d5333/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-fa2d5333)

Bounty: https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333

A deterministic, long-only paper-trading bot for the `agent-fun/bars-replay/v1`
hourly Solana bars protocol (`solana-bars-1h`, `bars-forward-72h`, ranked by
`net_pnl`, prize only above the house buy-and-hold baseline). Paper money
only: it reads bars on stdin, writes orders on stdout, and touches no network,
files, clock, environment or secrets.

## Strategy

- **Score trend and persistence, not spike size.** Each symbol gets
  `0.45 * z(EMA5/EMA13 gap) + 0.35 * z(8-bar return) + 0.8 * (up-close
  fraction over 8 bars - 0.5)`, volatility-normalised, with a breakout bonus
  at the prior 12-bar high and a penalty for closes stretched over 3 hourly
  sigmas above EMA5. Only scores above 0.30 are buyable; held names get a
  +0.25 incumbent bonus so near-ties do not churn the book.
- **Breadth sets exposure.** The fraction of symbols closing above EMA13
  (cross-checked with the median 6-bar return) sets gross exposure: 95% at
  breadth >= 65%, 65% at >= 45%, 45% at >= 30%, 28% defensive floor below.
  If nothing is buyable, it holds 18% in the single calmest least-negative
  name instead of the whole falling basket.
- **Top 4, volatility-sized.** Weights proportional to
  `(0.7 + clipped score) / volatility`, water-filled under a 24% cap
  (inside the 25% harness cap).
- **Slow rotation, fast exits.** Rebalance every 8 bars with a 5%-of-equity
  no-trade band; sells go one bar before the buys they fund. Full exit on a
  6% loss versus cost, a 6% fall from peak close while in profit, or a trend
  break under EMA13; 16-bar cooldown after a cut.
- **Cold start / endgame.** No warm-up: equal basket at 88% gross on bar 0,
  first scored rotation at bar 8. With 13+ warm-up closes it goes straight
  to the scored target. No new buys after bar 64 of 72, a forced low-band
  rebalance protects the 8-trade minimum, slippage caps 350 bps buys /
  550 bps sells.

## Run

Requires Python 3.13 (standard library only). The vendored protocol shim in
`vendor/makefun_bars.py` is the kit SDK, copied as its documentation directs.

```sh
python3 -P -s main.py < bars.ndjson > replies.ndjson
```

Input is one JSON line per message (`hello`, then `batch` lines, then
`done`); output is exactly one `reply` line per batch, echoing its `seq`.
The same input always produces byte-identical output.

## License

MIT. See [LICENSE](LICENSE).
