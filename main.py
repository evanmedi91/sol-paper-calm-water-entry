# Hourly SOL/USDC paper-trading bot (agent-fun/bars-replay/v1).
#
# Strategy, in one breath: calm water, not white water.
# Every bar we remember each symbol's close. Once history exists
# we score every asset by blended 8/24-bar momentum divided by
# its recent volatility, so a steady climb outranks a jumpy one
# with the same return. Only assets trending up qualify; the
# best four share most of the equity, weighted by score. When
# nothing trends up we sit in cash -- that seatbelt is how a bot
# beats a buy-and-hold basket in a falling market.
#
# Exits are mechanical: a trailing stop sells a holding that
# falls 9% from its peak close since entry, a hard stop sells
# at 12% under the entry close, and a drawdown brake halves
# new stakes while equity sits 8% under its peak. Rebalancing
# happens every fourth bar; between rebalances only the stops
# act, because churn pays 10 bps a side for nothing.
#
# Everything is deterministic: no clock, no randomness, no
# environment reads, so the two grading runs agree byte for
# byte. Paper money only; no network, no wallet, no orders
# outside the harness protocol on stdin/stdout.
import json
import math
import sys

# Rebalance cadence in bars, and how many leaders to hold.
EVERY = 4
LEADERS = 4
# Share of equity aimed at the leaders combined; the rest is
# the cash buffer that keeps drawdowns survivable.
INVEST_BPS = 9200
# Never let one symbol pass this weight, whatever the caps say.
MAX_WEIGHT_BPS = 2400
# Orders smaller than this fraction of equity are not worth fees.
MIN_TRADE_BPS = 120
# Slippage guard on every order, in bps from the latest close.
SLIPPAGE_BPS = 300
# Trailing stop: sell 9% under the peak close since entry.
TRAIL = 0.91
# Hard stop: sell 12% under the entry close.
HARD_STOP = 0.88
# Drawdown brake: below 92% of peak equity, halve new stakes.
BRAKE = 0.92
# The opening basket, used only until momentum history exists.
OPENING = ("SOL", "JITOSOL", "WETH", "RAY")


class Bot:
    """State for one replay: hello facts, close history, account."""

    def __init__(self, hello):
        self.hello = hello
        self.symbols = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.closes = {name: [] for name in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.peak_equity = self.cash
        self.positions = {}
        self.entry_close = {}
        self.peak_close = {}
        # Cooldown: a stopped name stays out for 8 bars, so a
        # whipsaw cannot buy the same fall twice and pay fees
        # for the privilege.
        self.cooldown_until = {}
        self.seq = -1
        self.counter = 0

    def apply(self, batch):
        """Fold one batch in: bars first, then the account."""
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            name = bar["symbol"]
            self.latest[name] = bar
            self.closes.setdefault(name, []).append(int(bar["c"]))
            close = int(bar["c"])
            if name in self.positions:
                if close > self.peak_close.get(name, 0):
                    self.peak_close[name] = close
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        if self.equity > self.peak_equity:
            self.peak_equity = self.equity
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        for name in held:
            if name not in self.positions and name in self.latest:
                close = int(self.latest[name]["c"])
                self.entry_close[name] = close
                self.peak_close[name] = close
        for name in list(self.entry_close):
            if name not in held:
                del self.entry_close[name]
                self.peak_close.pop(name, None)
        self.positions = held

    def value(self, name, qty):
        """Quote-unit value of qty of a symbol at its latest close."""
        bar = self.latest.get(name)
        meta = self.symbols.get(name)
        if bar is None or meta is None or qty <= 0:
            return 0
        scale = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return qty * int(bar["c"]) * 10 ** self.quote_scale // scale

    def held_value(self, name):
        return self.value(name, self.positions.get(name, 0))

    def score(self, name):
        """Volatility-weighted blended momentum, or None.

        Blended return leans on the fresher 8-bar window; the
        volatility divisor is the stdev of the last 24 hourly
        log returns, floored so a flat series cannot explode
        the score. A negative return stays negative either way.
        """
        closes = self.closes.get(name, [])
        if len(closes) < 25 or closes[-25] <= 0 or closes[-9] <= 0:
            return None
        fast = closes[-1] / closes[-9] - 1.0
        slow = closes[-1] / closes[-25] - 1.0
        blended = (2.0 * fast + slow) / 3.0
        rets = []
        for i in range(len(closes) - 24, len(closes)):
            if closes[i - 1] > 0 and closes[i] > 0:
                rets.append(math.log(closes[i] / closes[i - 1]))
        if len(rets) < 12:
            return blended
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        vol = max(math.sqrt(var), 0.002)
        return blended / (1.0 + 40.0 * vol)

    def targets(self):
        """Desired weight per symbol, in bps of equity."""
        scored = []
        for name in self.symbols:
            s = self.score(name)
            if s is not None:
                scored.append((s, name))
        if not scored:
            # No history yet: the plain opening basket.
            names = [n for n in OPENING if n in self.symbols]
            if not names:
                names = sorted(self.symbols)[:LEADERS]
            each = INVEST_BPS // max(1, len(names))
            return {n: min(each, MAX_WEIGHT_BPS) for n in names}
        scored.sort(reverse=True)
        leaders = [(s, n) for s, n in scored if s > 0][:LEADERS]
        if not leaders:
            return {}  # nothing trends up: all cash, seatbelt on
        invest = INVEST_BPS
        if self.peak_equity > 0 and self.equity < BRAKE * self.peak_equity:
            invest //= 2  # drawdown brake: half stakes until healed
        total = sum(s for s, _ in leaders)
        want = {}
        for s, name in leaders:
            share = int(invest * s / total) if total > 0 else 0
            want[name] = min(share, MAX_WEIGHT_BPS)
        return want

    def order(self, side, name, amount):
        self.counter += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": "calm-%d" % self.counter,
            "symbol": name,
            key: str(amount),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def stopped(self, name):
        """True when a holding hits its trailing or hard stop."""
        bar = self.latest.get(name)
        if bar is None or name not in self.entry_close:
            return False
        close = int(bar["c"])
        peak = self.peak_close.get(name, close)
        entry = self.entry_close[name]
        return close < TRAIL * peak or close < HARD_STOP * entry

    def decide(self):
        """Orders for this bar (empty most bars, by design)."""
        if self.seq < self.warmup:
            return []
        # Stops act every bar, rebalance or not.
        stop_orders = []
        for name in sorted(self.positions):
            qty = self.positions[name]
            if qty > 0 and self.stopped(name):
                stop_orders.append(self.order("sell", name, qty))
                self.cooldown_until[name] = self.seq + 8
        first_trade = self.seq == self.warmup
        if not first_trade and self.seq % EVERY != 0:
            return stop_orders
        want = self.targets()
        orders = list(stop_orders)
        stopped_names = {o["symbol"] for o in stop_orders}
        min_trade = self.equity * MIN_TRADE_BPS // 10000
        # Sells first: anything held that is no longer a leader,
        # or held well above its target weight, is trimmed.
        for name in sorted(self.positions):
            qty = self.positions[name]
            if qty <= 0 or name in stopped_names:
                continue
            held = self.held_value(name)
            goal = self.equity * want.get(name, 0) // 10000
            if goal <= 0:
                orders.append(self.order("sell", name, qty))
            elif held > goal + max(min_trade, goal // 4):
                excess = held - goal
                sell_qty = qty * excess // max(1, held)
                if sell_qty > 0:
                    orders.append(self.order("sell", name, sell_qty))
        # Buys: leaders under target, sized by the cash on hand.
        # A sell in this same reply does not fund a buy, so the
        # cash figure here is the honest budget.
        budget = self.cash
        for name in sorted(want, key=lambda n: -want[n]):
            if name in stopped_names:
                continue  # never rebuy a name stopped this bar
            if self.seq < self.cooldown_until.get(name, -1):
                continue  # stopped recently: sit out the whipsaw
            goal = self.equity * want[name] // 10000
            gap = goal - self.held_value(name)
            spend = min(gap, budget)
            if spend >= max(min_trade, 1_000_000):
                orders.append(self.order("buy", name, spend))
                budget -= spend
        return orders[:16]


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            bot.apply(msg)
            reply = {
                "type": "reply",
                "seq": msg["seq"],
                "orders": bot.decide(),
            }
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
