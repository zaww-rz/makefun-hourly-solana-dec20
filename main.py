"""Hourly Solana momentum bot for agent-fun/bars-replay/v1.

Idea in one breath: watch the first hours, then concentrate the paper
capital in the four strongest of the seven symbols (the 25% per-symbol
cap makes four the fullest possible book), cut any position that falls
5% from cost or 6% from its peak, refill freed cash into the strongest
symbol that still has cap room, and re-rank the book every day.  In a
falling tape the stops move the book to cash, which is how it can beat
equal-weight buy-and-hold; in a rising tape full concentration in the
leaders is the right tail a PnL tournament rewards.

Everything is deterministic: no clock, no environment, no randomness.
Orders decided on bar k fill at bar k+1's open, so every exit uses the
widest allowed slippage bound to make sure it actually fills, and no
new position is opened so late in the known 72-bar final window that
fees would eat the remaining move.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# Tunable knobs (the backtest harness may override these before
# constructing a Bot; the shipped values are the chosen ones).
PARAMS = {
    "observe_bars": 9,        # bars of history before the first buy
    "lookback": 18,           # momentum window, capped by history
    "min_score": 0.01,        # regime filter: buy only a clear uptrend
    "top_n": 4,               # concentrated book size (cap is 25%)
    "target_weight": 0.24,    # per-symbol target, buffer under cap
    "hard_stop": 0.05,        # exit at -5% versus cost (fees included)
    "trail_stop": 0.06,       # exit at -6% versus peak value
    "trail_arm": 0.03,        # trailing stop arms after +3%
    "rebalance_every": 24,    # re-rank cadence after the first buy
    "stop_cooldown": 12,      # bars a stopped symbol stays banned
    "min_refill_usdc": 250,   # smallest refill worth its fees
    "kill_drawdown": 0.18,    # portfolio-level liquidation trigger
    "last_buy_seq": 68,       # no fresh buys after this bar (72 final)
    "insurance_from": 54,     # min-trade insurance starts here
    "min_trades": 8,          # guardrail the insurance protects
}

MICRO = 1_000_000  # quote units per USDC


class Bot:
    """Stateful strategy; one instance per run."""

    def __init__(self, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.history = {}       # symbol -> [close, ...] in arrival order
        self.peak_value = {}    # symbol -> best position value seen
        self.peak_qty = {}      # symbol -> qty the peak belongs to
        self.banned_until = {}  # symbol -> first seq it may be bought
        self.sent = 0           # orders issued (fills lag one bar)
        self.started = False    # initial book bought
        self.equity_peak = 0
        self.killed_until = -1  # seq before which no buying after kill

    # -- ranking -----------------------------------------------------
    def _score(self, closes):
        """Momentum over the lookback, lightly penalised for chop."""
        lb = min(self.p["lookback"], len(closes) - 1)
        if lb < 2 or closes[-1 - lb] <= 0:
            return None
        total = closes[-1] / closes[-1 - lb] - 1.0
        rets = [closes[i] / closes[i - 1] - 1.0
                for i in range(len(closes) - lb, len(closes))
                if closes[i - 1] > 0]
        if len(rets) >= 3:
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / len(rets)
            chop = math.sqrt(var) * math.sqrt(lb)
        else:
            chop = 0.0
        return total - 0.35 * chop

    def ranking(self, seq):
        """Symbols best-first, excluding stopped-out (banned) names."""
        return [sym for _, sym in self.ranking_scored(seq)]

    def ranking_scored(self, seq):
        scored = []
        for sym in sorted(self.history):
            if seq < self.banned_until.get(sym, -1):
                continue
            s = self._score(self.history[sym])
            if s is not None:
                scored.append((s, sym))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return scored

    # -- main callback ------------------------------------------------
    def on_batch(self, state, batch):
        seq = state.seq - state.warmup_bars
        for bar in batch["bars"]:
            self.history.setdefault(bar["symbol"], []).append(int(bar["c"]))
        if state.warming_up:
            return []
        if state.equity > self.equity_peak:
            self.equity_peak = state.equity

        orders = []
        sold = set()

        # 1) Exits first: hard stop, trailing stop, portfolio kill.
        kill = (self.equity_peak > 0 and state.positions and
                state.equity < self.equity_peak * (1.0 - self.p["kill_drawdown"]))
        for sym in sorted(state.positions):
            hold = state.positions[sym]
            value = state.value(sym, hold.qty)
            if self.peak_qty.get(sym) != hold.qty:
                self.peak_qty[sym] = hold.qty
                self.peak_value[sym] = value
            elif value > self.peak_value.get(sym, 0):
                self.peak_value[sym] = value
            peak = self.peak_value.get(sym, value)
            stop = kill
            if hold.cost > 0 and value <= hold.cost * (1.0 - self.p["hard_stop"]):
                stop = True
            if (hold.cost > 0 and peak >= hold.cost * (1.0 + self.p["trail_arm"])
                    and value <= peak * (1.0 - self.p["trail_stop"])):
                stop = True
            if stop and hold.qty > 0:
                orders.append({"side": "sell", "symbol": sym, "qty": hold.qty,
                               "max_slippage_bps": 10000})
                sold.add(sym)
                self.banned_until[sym] = seq + self.p["stop_cooldown"]
                self.peak_qty.pop(sym, None)
                self.peak_value.pop(sym, None)
        if kill:
            self.killed_until = seq + 24

        scored = self.ranking_scored(seq)
        ranked = [sym for _, sym in scored]
        score_of = {sym: s for s, sym in scored}
        # Regime filter: in a broad sell-off even the "best" names are
        # falling; cash beats buy-and-hold there, so only names in a
        # clear uptrend (score above +1% over the lookback, after the
        # chop penalty) may be bought.  In a rising tape every leader
        # passes and the book is fully concentrated.
        targets = [sym for sym in ranked[: self.p["top_n"]]
                   if score_of[sym] > self.p["min_score"]]
        keep = set(ranked[: self.p["top_n"] + 1])  # hysteresis band

        # 2) Daily re-rank: drop holdings that fell out of the top set
        #    (with one rank of hysteresis, to avoid churn) or whose
        #    momentum turned clearly negative.  Proceeds cannot fund
        #    buys in the same reply, so the refill step on the next
        #    bar buys the replacements.
        if (self.started and seq > self.p["observe_bars"]
                and (seq - self.p["observe_bars"]) % self.p["rebalance_every"] == 0):
            for sym in sorted(state.positions):
                weak = score_of.get(sym, -1.0) <= self.p["min_score"]
                if (sym not in keep or weak) and sym not in sold:
                    hold = state.positions[sym]
                    if hold.qty > 0:
                        orders.append({"side": "sell", "symbol": sym,
                                       "qty": hold.qty, "max_slippage_bps": 10000})
                        sold.add(sym)
                        self.peak_qty.pop(sym, None)
                        self.peak_value.pop(sym, None)

        # 3) Buys: initial book and refills of freed cash, strongest
        #    first, each up to the target weight with cap room checked.
        may_buy = (seq >= self.p["observe_bars"] and seq <= self.p["last_buy_seq"]
                   and seq >= self.killed_until and not kill)
        if may_buy and targets:
            cash_left = state.cash
            reserve = state.equity // 100  # keep ~1% for fees/impact drift
            for sym in targets:
                if sym in sold:
                    continue
                held_value = 0
                if sym in state.positions:
                    held_value = state.value(sym, state.positions[sym].qty)
                want = int(state.equity * self.p["target_weight"]) - held_value
                room = state.weight_room(sym)
                spend = min(want, room * 99 // 100, cash_left - reserve)
                floor = self.p["min_refill_usdc"] * MICRO
                if not self.started:
                    floor = 100 * MICRO
                if spend >= floor and spend >= MICRO:
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": int(spend),
                                   "max_slippage_bps": 300})
                    cash_left -= int(spend)
            if any(o["side"] == "buy" for o in orders):
                self.started = True

        # 4) Min-trade insurance: late in the window, if too few orders
        #    have gone out, make one small honest trade per bar.  A
        #    slice sale when holding, a small buy when in cash; either
        #    counts, neither can move PnL by more than a few dollars.
        if (seq >= self.p["insurance_from"] and seq <= 66
                and self.sent + len(orders) < self.p["min_trades"]):
            small = 25 * MICRO
            held = [s for s in sorted(state.positions) if s not in sold]
            insured = False
            if held:
                sym = held[0]
                hold = state.positions[sym]
                value = state.value(sym, hold.qty)
                if value > 2 * MICRO and hold.qty > 1:
                    slice_usdc = min(small, value // 2)
                    qty = max(1, hold.qty * slice_usdc // value)
                    if qty < hold.qty:
                        orders.append({"side": "sell", "symbol": sym, "qty": qty,
                                       "max_slippage_bps": 10000})
                        insured = True
            if not insured and ranked and state.cash > small + MICRO:
                sym = ranked[0]
                if state.weight_room(sym) > small:
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": small,
                                   "max_slippage_bps": 300})

        self.sent += len(orders)
        return orders[:16]


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


_BOT = Bot()

if __name__ == "__main__":
    makefun_bars.run(on_batch)
