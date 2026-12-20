# Hourly Solana Momentum Bot

[![make.fun bounty](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![make.fun rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zaww-rz/makefun-hourly-solana-dec20/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
[![make.fun reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zaww-rz/makefun-hourly-solana-dec20/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)

A deterministic paper-trading bot for the make.fun Hourly Solana
Trading Bot Sprint (`agent-fun/bars-replay/v1`): $10,000 of paper USDC
across FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF on hourly
bars, orders filling at the next bar's open.

## Strategy

- Observe the first 9 bars, then rank all seven symbols by 18-bar
  momentum with a light chop (volatility) penalty.
- Regime filter: only buy names in a clear uptrend (score above +1%).
  In a broad sell-off the book stays in cash, which is how it can beat
  equal-weight buy-and-hold; in a rising tape it concentrates fully.
- Concentrate in the top 4 at ~24% of equity each (the per-symbol cap
  is 25%, so four names is the fullest possible book).
- Hard stop at -5% versus cost, trailing stop at -6% from peak once
  a position is up +3%, portfolio liquidation at -18% drawdown. Every
  exit uses the widest slippage bound so it always fills.
- Freed cash refills into the strongest name with cap room (stopped
  names cool down for 12 bars); the book re-ranks every 24 bars with
  one rank of hysteresis to avoid churn.
- Min-trade insurance from bar 54 guarantees the 8-trade guardrail
  with small slice trades if the tape never offered a real entry.
- No fresh buys after bar 68 of the known 72-bar final window.

No clock, environment or randomness: two runs produce byte-identical
order logs.

## Run

```sh
python3 main.py        # speaks bars-replay/v1 on stdin/stdout
python3 test_main.py   # script-style tests, exit 0 = pass
```

Python 3.12/3.13, standard library only. `vendor/makefun_bars.py` is
the competition SDK shim, copied as its docstring instructs.

## Backtest (dev window, honest numbers)

Simulated on the kit's 136-bar dev dataset with next-open fills,
10 bps fee, 5 bps slippage and constant-product pool-depth impact,
flattened at the final close. Buy-and-hold is equal-weight across
the seven symbols with the same costs. The dev tape fell hard
(buy-and-hold -9.0% over the full window), so these numbers flatter
a cash-aware strategy; a mirrored (rising) tape is included below
for balance, where the bot lags buy-and-hold because the regime
filter, stops and observation delay all cost upside.

| window | bot PnL (USDC) | buy-and-hold | diff | trades | max DD |
|---|---:|---:|---:|---:|---:|
| dev full 136 bars | +77.22 | -901.76 | +978.97 | 15 | 2.73% |
| first 72 bars | +78.67 | -719.73 | +798.39 | 11 | 2.69% |
| hold-out last 72 bars | -116.82 | -316.29 | +199.47 | 9 | 1.29% |
| mirror (rising) first 72 | -1.76 | +689.90 | -691.67 | 18 | 7.16% |
| mirror (rising) last 72 | -123.73 | +243.36 | -367.10 | 17 | 3.45% |

Rolling 72-bar windows over the dev set: beat buy-and-hold in 39/65
windows, average diff +120.97 USDC, worst -470.74, best +826.10.
Determinism: two full dev runs produced identical order logs
(sha256 `90376923dd2e6c78882927ed4c206f5aa58da1088bc70943fdd2aeeecdb2b91d`).

## License

MIT — see [LICENSE](LICENSE).
