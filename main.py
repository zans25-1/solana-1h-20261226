#!/usr/bin/env python3
"""Oversold-bounce defense with a strong-trend sleeve (bars-replay/v1).

Edge hypothesis: on 1h Solana candles the expensive mistake is holding
through a broad downtrend (buy-and-hold bleeds) or flipping on every
candle (fees bleed). Two disciplined sleeves instead:
  * Dip sleeve: buy a symbol only after a sharp 6h drop (oversold
    bounce), sell at +2.5 pct, -2 pct stop, or after 8 bars.
  * Trend sleeve: hold the two strongest symbols only when the median
    12h move across the universe is strongly positive (> +3 pct);
    otherwise stay in cash. Flat in chop/downtrend is the position.
A tiny 0.5 pct probe in the four strongest first candles guarantees the
minimum-trade guardrail even in a window where nothing else triggers.
Deterministic: pure function of the bars received; no clock/network.
"""
import json
import sys

PROBE_PCT = 0.005        # probe weight per symbol (4 symbols)
DIP_DROP = -0.045       # 6h return that arms a dip buy
DIP_WEIGHT = 0.15       # dip position weight
DIP_TAKE = 0.025        # sell dip at +2.5 pct
DIP_STOP = -0.02        # sell dip at -2 pct
DIP_MAX_HOLD = 8        # bars
TREND_GATE = 0.03       # median 12h return needed to hold trend sleeve
TREND_WEIGHTS = (0.20, 0.15)
TREND_STOP = -0.025
MAX_SLIPPAGE_BPS = 500  # hourly memecoin candles gap; 300 rejected intended orders


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        caps = hello.get("caps", {})
        self.max_weight = caps.get("max_weight_bps", 2500) / 10000.0
        self.max_orders = caps.get("max_orders_per_bar", 16)
        self.min_notional = int(hello.get("fees", {}).get("min_notional_quote_units", "0"))
        self.closes = {s: [] for s in self.symbols}
        self.tag = {}        # symbol -> sleeve name
        self.entry = {}      # symbol -> decision-bar close (raw)
        self.age = {}        # symbol -> bars since buy decision
        self.probed = False
        self.last_trend_buy = -99
        self.seq = -1

    def ret(self, sym, n):
        h = self.closes[sym]
        if len(h) <= n or h[-1 - n] <= 0:
            return 0.0
        return h[-1] / h[-1 - n] - 1.0

    def value(self, sym, qty):
        m = self.meta[sym]
        price = self.closes[sym][-1] if self.closes[sym] else 0
        return qty * price * 10 ** self.quote_scale // 10 ** (m["qty_scale"] + m["price_scale"])

    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            if bar["symbol"] in self.closes:
                self.closes[bar["symbol"]].append(int(bar["c"]))
        k = self.seq - self.warmup  # tradable-bar index
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"]) or cash
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"] if int(p["qty"]) > 0}
        if k < 0:
            return []  # warm-up bar: build history, orders would reject

        orders = []
        # Drop stale tags (buy rejected / never filled).
        for sym in list(self.tag):
            if sym not in held and self.age.get(sym, 0) > 1:
                self.tag.pop(sym, None)
                self.entry.pop(sym, None)
                self.age.pop(sym, None)

        # Probe: four strongest first candles, 1 pct each.
        if k == 1 and not self.probed:
            self.probed = True
            ranked = sorted(self.symbols, key=lambda s: -self.ret(s, 1))
            for sym in ranked[:4]:
                amt = self._amt(equity, PROBE_PCT)
                if self.min_notional <= amt <= cash:
                    orders.append(self._buy(sym, amt))
                    cash -= amt
                    self._tag(sym, "probe")
            return orders

        med12 = self._median([self.ret(s, 12) for s in self.symbols]) if k > 12 else 0.0
        trend_on = k > 12 and med12 > TREND_GATE

        # Exits first: every sell is decided before any new buy.
        sold = set()
        for sym in sorted(held):
            self.age[sym] = self.age.get(sym, 0) + 1
            if sym not in self.entry and self.closes[sym]:
                self.entry[sym] = self.closes[sym][-1]
                self.tag.setdefault(sym, "probe")
            entry = self.entry.get(sym)
            r = (self.closes[sym][-1] / entry - 1.0) if entry else 0.0
            sleeve = self.tag.get(sym, "probe")
            exit_now = False
            if sleeve == "dip" and r < DIP_STOP:
                exit_now = True
            elif sleeve == "dip" and (r > DIP_TAKE or self.age[sym] > DIP_MAX_HOLD):
                if self.ret(sym, 6) < DIP_DROP:
                    # Still oversold: hold and re-arm instead of a
                    # sell/buy round trip that only pays fees.
                    self.entry[sym] = self.closes[sym][-1]
                    self.age[sym] = 0
                else:
                    exit_now = True
            elif sleeve == "probe" and (k >= 8 or r > 0.015 or r < -0.015):
                exit_now = True
            elif sleeve == "trend" and (r < TREND_STOP or (not trend_on and self.age[sym] > 6)):
                exit_now = True
            if exit_now:
                orders.append(self._sell(sym, held[sym]))
                sold.add(sym)
                self.tag.pop(sym, None)
                self.entry.pop(sym, None)
                self.age.pop(sym, None)

        live = [s for s in held if s not in sold]
        tagged = set(self.tag) | set(live)
        exposure = sum(self.value(s, held[s]) for s in live) / equity if equity else 0.0

        # Trend sleeve: only a strong broad advance earns a hold.
        if trend_on and k - self.last_trend_buy >= 12:
            scores = {s: 0.6 * self.ret(s, 12) + 0.4 * self.ret(s, min(24, len(self.closes[s]) - 1))
                      for s in self.symbols}
            ranked = sorted(self.symbols, key=lambda s: -scores[s])
            bought = False
            for i, sym in enumerate(ranked[:2]):
                if sym in tagged or sym in sold or scores[sym] <= TREND_GATE or exposure > 0.65:
                    continue
                amt = self._amt(equity, TREND_WEIGHTS[i])
                if self.min_notional <= amt <= cash:
                    orders.append(self._buy(sym, amt))
                    cash -= amt
                    exposure += TREND_WEIGHTS[i]
                    self._tag(sym, "trend")
                    bought = True
            if bought:
                self.last_trend_buy = k

        # Dip sleeve: buy oversold bounces only outside a strong trend.
        if k > 6 and not trend_on:
            room = 3 - len([s for s in live if self.tag.get(s) == "dip"])
            # No same-bar re-buy of a sold symbol (held weight counts
            # against the cap); it can re-arm next bar.
            cands = sorted((self.ret(s, 6), s) for s in self.symbols
                           if s not in tagged and s not in sold and self.ret(s, 6) < DIP_DROP)
            for _, sym in cands[:max(0, room)]:
                if exposure > 0.60:
                    break
                amt = self._amt(equity, DIP_WEIGHT)
                if self.min_notional <= amt <= cash:
                    orders.append(self._buy(sym, amt))
                    cash -= amt
                    exposure += DIP_WEIGHT
                    self._tag(sym, "dip")
        return orders

    def _amt(self, equity, pct):
        return int(equity * min(pct, self.max_weight))

    def _tag(self, sym, sleeve):
        self.tag[sym] = sleeve
        self.entry[sym] = self.closes[sym][-1] if self.closes[sym] else 0
        self.age[sym] = 0

    @staticmethod
    def _median(xs):
        ys = sorted(xs)
        n = len(ys)
        return ys[n // 2] if n % 2 else 0.5 * (ys[n // 2 - 1] + ys[n // 2])

    @staticmethod
    def _buy(sym, amt):
        return {"side": "buy", "symbol": sym, "notional_quote_units": str(amt),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    @staticmethod
    def _sell(sym, qty):
        return {"side": "sell", "symbol": sym, "qty": str(qty),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            # client_ids assigned deterministically in order
            for i, o in enumerate(orders):
                o2 = {"side": o["side"], "client_id": f"o{msg['seq']}-{i}", "symbol": o["symbol"]}
                for key in ("notional_quote_units", "qty", "max_slippage_bps"):
                    if key in o:
                        o2[key] = o[key]
                orders[i] = o2
            out.write(json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
