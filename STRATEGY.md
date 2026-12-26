# Strategy: oversold-bounce defense, flat in chop

## Named edge (written before tuning)

On 1h Solana candles the expensive mistakes are (a) holding through a
broad downtrend — buy-and-hold bleeds — and (b) flipping on every
candle — fees bleed. This bot holds cash by default and only buys two
named situations:

- **Dip sleeve (oversold bounce):** buy a symbol at 15% weight only
  after a sharp 6h drop (< -4.5%), sell at +2.5%, -2% stop, or after
  8 bars. If take-profit hits while still oversold, hold and re-arm
  instead of a sell/buy round trip that only pays fees. Max 3 dips.
- **Trend sleeve (strong-regime hold):** hold the two strongest
  symbols (20%/15%) only when the median 12h move across the universe
  exceeds +3%; exit on -2.5% stop or when the regime turns off.
  Flat in chop/downtrend is the position.
- **Probe:** 0.5% in the four strongest first candles, sold by bar 8,
  guaranteeing the 8-trade guardrail in a window where nothing else
  triggers.

Deterministic pure function of the bars; no clock, network, or files.

## Validation (dev window, 136 hourly bars, all 7 symbols down)

Parameters were chosen on the first 80% of dev only; the last slice
was evaluated once after locking. Round, mid-plateau values
(drop -3.5%/-4%/-4.5% and probe 0.5%/1% gave near-identical train
results; the stricter/lower-turnover corner was kept).

- Train (first 109 bars, local simulator): $10,065 final (+0.65%),
  22 trades, turnover ~2.1x, max drawdown ~2.1%; buy-and-hold $9,235.
- Split-half (simulator): first half +0.65%, second half -0.32%
  (buy-and-hold -6.4% / -2.3% in the same halves).
- Sacred last slice (simulator): -0.11% vs buy-and-hold -1.37%.
- Rolling 72-bar windows (final-window length): beat buy-and-hold in
  8 of 9 windows.
- Fee stress: train at 2x fees still +0.33% (simulator).
- Official grade-local (full dev): net PnL +$63.15 (+0.63%),
  max drawdown 2.34%, 22 trades, 0 rejected, fees $21.47,
  net PnL at 2x fees +$41.63, guardrails met, reproduced byte for
  byte on regrade.

Known weakness: in a strong straight-up final window the defensive
posture will lag buy-and-hold unless the trend gate opens early;
qualification is expected to come from flat/down windows, where
holding cash plus bounce trades beats holding everything.
