"""Регрессионные тесты: каждый тест — реальная ошибка, которая уже случалась. Без сети.
Запуск: python -m unittest discover -s tests -v"""
import copy
import time
import unittest

import yaml

from src import audit, collect, risk, track, watch

CFG = yaml.safe_load(open("config.yaml"))
H = 3600_000


def candle(t, o, h, l, c):
    return [t, o, h, l, c, 1.0]


class DataSource(unittest.TestCase):
    def test_delisted_pair_rejected(self):
        # XMR: Binance отдавал замороженную цену 118.7 при реальной ~347
        self.assertFalse(collect.same_asset(118.7, 347.4))
        self.assertFalse(collect.same_asset(0.0, 0.9997))      # DAI: нулевая цена
        self.assertTrue(collect.same_asset(3.11, 3.12))
        self.assertFalse(collect.same_asset(None, 3.1))

    def test_stale_candles_dropped(self):
        old = int(time.time() * 1000) - 30 * 24 * H
        real = collect.klines
        collect.klines = lambda p, i, l=220, s=None: [candle(old + k * H, 1, 1, 1, 1) for k in range(l)]
        try:
            self.assertEqual(collect.klines_many(["XMRUSDT"]), {})
        finally:
            collect.klines = real


class Triggers(unittest.TestCase):
    def test_already_satisfied_trigger_removed(self):
        # ALGO: «выше 0.086» при цене уже 0.10 — сработал бы сразу
        wl = [{"symbol": "ALGO", "direction": "above", "level": 0.086},
              {"symbol": "HBAR", "direction": "above", "level": 0.0496}]
        coins = {"ALGO": {"price": 0.1007}, "HBAR": {"price": 0.0478}}
        out = risk.filter_watchlist(wl, coins, log=lambda *_: None)
        self.assertEqual([w["symbol"] for w in out], ["HBAR"])

    def test_levels_parsed_from_text(self):
        self.assertEqual(watch._levels({"then": "лонг, стоп 0.082, цели 0.1012/0.1048/0.1118."}), (0.082, [0.1012, 0.1048, 0.1118]))
        self.assertEqual(watch._levels({"then": "Шорт, стоп 1,702, цели 1,618 / 1,580."}), (1702.0, [1618.0, 1580.0]))

    def _rep(self, block=None):
        return {"context": {"btc_filter": {"block": block, "why": "BTC против лонгов"}}, "table": [], "filters": {}}

    def test_trigger_checked_against_live_price(self):
        # ALGO: вход 0.1, стоп 0.082, цель 0.1012 — риск 18% ради 1%
        w = {"action": "long", "stop": 0.082, "targets": [0.1012, 0.1048]}
        ok, why = watch.check_trigger(w, "ALGO", 0.1038, self._rep(), CFG)
        self.assertIsNone(ok)
        self.assertIn("прибыль/риск", why)

    def test_trigger_respects_btc_filter(self):
        w = {"action": "long", "stop": 0.082, "targets": [0.098]}
        self.assertIsNone(watch.check_trigger(w, "ALGO", 0.0865, self._rep("long"), CFG)[0])
        ok, _ = watch.check_trigger(w, "ALGO", 0.0865, self._rep(None), CFG)
        self.assertEqual(ok["rr"], 2.56)


class Accounting(unittest.TestCase):
    def _nexo(self):
        t0 = int(time.time() * 1000) - 10 * H
        return {"id": "t-NEXO-short", "symbol": "NEXO", "pair": "NEXOUSDT", "action": "short", "basket": "swing",
                "entry": [0.573, 0.581], "stop": 0.5925, "targets": [0.544, 0.5111], "status": "pending", "events": [],
                "created_ms": t0, "checked_ms": t0, "expires_ms": t0 + 100 * H, "valid_until_ms": t0 + 50 * H,
                "hold_h": 12, "votes": []}, t0

    def _run(self, s, candles):
        real = track.klines
        track.klines = lambda *a, **k: candles
        try:
            track.update([s])
        finally:
            track.klines = real

    def test_r_measured_from_stop_at_entry(self):
        # NEXO: стоп подтянули 0.5925 → 0.5815 после входа, R раздулся до 7.33 вместо 2.13
        s, t0 = self._nexo()
        self._run(s, [candle(t0, 0.57, 0.579, 0.569, 0.575)])
        self.assertEqual(s["status"], "active")
        self.assertEqual(s["stop0"], 0.5925)
        s["stop"] = 0.5815  # совет подтянул стоп
        self._run(s, [candle(s["checked_ms"], 0.57, 0.571, 0.540, 0.545)])
        self.assertEqual(s["status"], "tp")
        self.assertEqual(s["r"], 2.13)

    def test_moved_stop_hit_is_not_minus_one(self):
        s, t0 = self._nexo()
        self._run(s, [candle(t0, 0.57, 0.579, 0.569, 0.575)])
        s["stop"] = 0.5815
        self._run(s, [candle(s["checked_ms"], 0.578, 0.583, 0.575, 0.58)])
        self.assertEqual(s["status"], "stopped")
        self.assertEqual(s["r"], -0.29)

    def test_breakeven_after_one_r(self):
        # +1R в нашу сторону → стоп в точку входа; возврат к входу = 0R, а не −1R
        s, t0 = self._nexo()
        self._run(s, [candle(t0, 0.57, 0.579, 0.569, 0.575)])
        self._run(s, [candle(s["checked_ms"], 0.575, 0.576, 0.560, 0.562)])   # 0.577−0.0155 = 0.5615 → +1R
        self.assertEqual(s["stop"], 0.577)
        self.assertTrue(any(ev.startswith("безубыток") for _, ev in s["events"]))
        self._run(s, [candle(s["checked_ms"], 0.565, 0.578, 0.564, 0.576)])
        self.assertEqual(s["status"], "stopped")
        self.assertEqual(s["r"], 0.0)

    def test_audit_fixes_wrong_r_and_flags_bad_levels(self):
        s, _ = self._nexo()
        s.update(status="tp", entry_px=0.577, stop=0.5815, r=7.33, closed_ms=1)  # старый учёт без stop0
        s["stop0"] = 0.5925
        bad = copy.deepcopy(s)
        bad.update(id="bad", status="active", targets=[0.60], r=None)  # цель шорта выше входа
        probs, fixed = audit.journal([s, bad], online=False)
        self.assertEqual(s["r"], 2.13)
        self.assertTrue(fixed)
        self.assertTrue(any("цель 1" in p for p in probs))


class RiskRules(unittest.TestCase):
    def _council(self, sym, act):
        return {"final_ideas": {"A": [{"symbol": sym, "action": act, "confidence": 70}],
                                "B": [{"symbol": sym, "action": act, "confidence": 70}]},
                "support": {}, "min_votes": 2}

    def test_btc_filter_blocks_alt_longs_in_downtrend(self):
        coins = {"BTC": {"d1": {"trend": "down"}, "h4": {"trend": "range"}}}
        self.assertEqual(risk.btc_filter(coins)["block"], "long")
        self.assertIsNone(risk.btc_filter(coins, off=True)["block"])

    def test_tight_stop_rejected(self):
        # QNT: стоп 2.4% у позиционной сделки при ATR 4h 2.9%
        coins = {"QNT": {"price": 147, "h4": {"atr%": 2.9}},
                 "BTC": {"d1": {"trend": "up"}, "h4": {"trend": "up"}}}
        plan = [{"symbol": "QNT", "action": "long", "basket": "spot_long", "trade_type": "position",
                 "entry": [142.5, 144.5], "stop": 140.0, "targets": [151.4], "confidence": 70}]
        ok, rej = risk.apply(plan, self._council("QNT", "long"), coins, CFG)
        self.assertFalse(ok)
        self.assertIn("в шуме", rej[0]["reject"])
        self.assertTrue(rej[0]["shadow"])



class TestAgentJunk(unittest.TestCase):
    def test_string_items_dropped(self):
        """16.12: ИИ вернул строку в списке идей → прогон упал с 'str' object has no attribute 'get'."""
        from src import council
        d = council._clean({"revised_ideas": ["SOL long", {"symbol": "SOL", "action": "long"}], "critique": "нет", "ideas": None})
        self.assertEqual(d["revised_ideas"], [{"symbol": "SOL", "action": "long"}])
        self.assertEqual(d["critique"], [])
        council.tally({"A": d["revised_ideas"]}, {"A": d}, {"B": council._clean({"critique": ["ok"]})}, {})

if __name__ == "__main__":
    unittest.main()
