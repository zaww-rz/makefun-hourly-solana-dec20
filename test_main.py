"""Script-style tests: python3 test_main.py (exit 0 = pass).

Builds synthetic hello/batch messages and drives the real Bot through
the vendored BarsState, checking concentration, cap respect, stop
exits, determinism and the min-trade insurance.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars
from main import Bot

SYMS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
MICRO = 1_000_000


def hello():
    return {
        "type": "hello",
        "protocol": "agent-fun/bars-replay/v1",
        "seed": "7",
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": str(10_000 * MICRO)},
        "symbols": [{"symbol": s, "qty_scale": 6, "price_scale": 6}
                    for s in SYMS],
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500},
        "warmup_bars": 0,
    }


def batch(seq, prices, cash, positions):
    bars = [{"symbol": s, "t": seq * 3600000, "o": str(prices[s]),
             "h": str(prices[s]), "l": str(prices[s]), "c": str(prices[s]),
             "c_depth": [str(10**15)], "o_depth": [str(10**15)]}
            for s in SYMS]
    equity = cash + sum(p["qty"] * prices[p["symbol"]] // MICRO
                        for p in positions)
    return {"type": "batch", "seq": seq, "t": seq * 3600000, "bars": bars,
            "fills": [],
            "account": {"cash_quote_units": str(cash),
                        "equity_quote_units": str(equity),
                        "positions": [{"symbol": p["symbol"],
                                       "qty": str(p["qty"]),
                                       "cost_quote_units": str(p["cost"])}
                                      for p in positions]}}


def drive(bot, seq_prices, cash=10_000 * MICRO, positions=None):
    """Drive the bot, filling each bar's orders at the next bar's price."""
    state = makefun_bars.BarsState(hello())
    book = {p["symbol"]: dict(p) for p in (positions or [])}
    pending = []
    out = []
    for seq, prices in enumerate(seq_prices):
        for o in pending:  # fills land at this bar's open (= price here)
            sym = o["symbol"]
            if o["side"] == "buy":
                spend = min(o["notional_quote_units"], cash)
                qty = spend * MICRO // prices[sym]
                cash -= spend
                held = book.setdefault(sym, {"symbol": sym, "qty": 0, "cost": 0})
                held["qty"] += qty
                held["cost"] += spend
            elif sym in book:
                qty = min(o["qty"], book[sym]["qty"])
                cash += qty * prices[sym] // MICRO
                book[sym]["cost"] = book[sym]["cost"] * (book[sym]["qty"] - qty) // max(1, book[sym]["qty"])
                book[sym]["qty"] -= qty
                if book[sym]["qty"] == 0:
                    del book[sym]
        b = batch(seq, prices, cash, list(book.values()))
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
        out.append(orders)
        pending = orders
    return out


def rising_prices(bars=12):
    # SOL/WETH/RAY/WIF climb at different rates; the rest fall.
    rates = {"SOL": 1.010, "WETH": 1.008, "RAY": 1.006, "WIF": 1.004,
             "POPCAT": 0.999, "JITOSOL": 0.998, "FARTCOIN": 0.997}
    seqs = []
    cur = {s: MICRO for s in SYMS}
    for _ in range(bars):
        seqs.append(dict(cur))
        cur = {s: int(cur[s] * rates[s]) for s in SYMS}
    return seqs


def test_concentration_and_cap():
    bot = Bot()
    out = drive(bot, rising_prices())
    buys = [o for orders in out for o in orders if o["side"] == "buy"]
    assert len(buys) == 4, buys
    assert {o["symbol"] for o in buys} == {"SOL", "WETH", "RAY", "WIF"}, buys
    for o in buys:
        assert o["notional_quote_units"] <= 2500 * MICRO, o  # 25% cap
        assert o["notional_quote_units"] >= 2000 * MICRO, o  # full sizing
    assert sum(o["notional_quote_units"] for o in buys) <= 10_000 * MICRO
    print("ok concentration/cap")


def test_no_buy_during_observation():
    bot = Bot()
    out = drive(bot, rising_prices())
    assert all(not orders for orders in out[:9]), out[:9]
    print("ok observation window")


def test_hard_stop_fires():
    bot = Bot()
    prices = rising_prices(10)
    # Book already held: SOL bought for 2400, now worth ~2000 (-16%).
    pos = [{"symbol": "SOL", "qty": 2_000_000, "cost": 2400 * MICRO}]
    state = makefun_bars.BarsState(hello())
    orders = []
    for seq, p in enumerate(prices):
        b = batch(seq, p, 7600 * MICRO, pos)
        state.apply_batch(b)
        orders = bot.on_batch(state, b)
    sells = [o for o in orders if o["side"] == "sell" and o["symbol"] == "SOL"]
    assert sells and sells[0]["qty"] == 2_000_000, orders
    assert sells[0]["max_slippage_bps"] == 10000
    print("ok hard stop")


def test_determinism():
    a = drive(Bot(), rising_prices(30))
    b = drive(Bot(), rising_prices(30))
    assert a == b
    print("ok determinism")


def test_insurance_min_trades():
    # Flat prices, no position, start late: bot must still trade.
    bot = Bot({"observe_bars": 60})  # suppress normal buys pre-54
    flat = [{s: MICRO for s in SYMS} for _ in range(70)]
    out = drive(bot, flat)
    late = [o for orders in out[54:67] for o in orders]
    assert len(late) >= 8, late
    print("ok min-trade insurance")


if __name__ == "__main__":
    test_concentration_and_cap()
    test_no_buy_during_observation()
    test_hard_stop_fires()
    test_determinism()
    test_insurance_min_trades()
    print("all tests passed")
