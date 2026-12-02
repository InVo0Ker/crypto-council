"""Индикаторы и скринер кандидатов по 4 корзинам. Все цифры считает код, не ИИ."""
from __future__ import annotations

from . import structure


def ema(xs: list[float], n: int) -> list[float]:
    k, out = 2 / (n + 1), []
    for i, x in enumerate(xs):
        out.append(x if i == 0 else x * k + out[-1] * (1 - k))
    return out


def rsi(closes: list[float], n: int = 14) -> float:
    if len(closes) <= n:
        return 50.0
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    return 100.0 if al == 0 else round(100 - 100 / (1 + ag / al), 1)


def atr(k: list[list], n: int = 14) -> float:
    trs = [max(r[2] - r[3], abs(r[2] - k[i - 1][4]), abs(r[3] - k[i - 1][4])) for i, r in enumerate(k) if i]
    if len(trs) < n:
        return 0.0
    a = sum(trs[:n]) / n
    for t in trs[n:]:
        a = (a * (n - 1) + t) / n
    return a


def macd_hist(closes: list[float]) -> tuple[float, float]:
    m = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    sig = ema(m, 9)
    h = [a - b for a, b in zip(m, sig)]
    return h[-1], h[-2]


def tf_stats(k: list[list]) -> dict:
    c = [r[4] for r in k]
    v = [r[5] for r in k]
    px = c[-1]
    e20, e50 = ema(c, 20)[-1], ema(c, 50)[-1]
    e200 = ema(c, 200)[-1] if len(c) >= 200 else None
    h, hp = macd_hist(c)
    vol_avg = sum(v[-21:-1]) / 20 if len(v) > 21 else (sum(v) / len(v))
    return {
        "rsi": rsi(c),
        "ema20": e20, "ema50": e50, "ema200": e200,
        "macd_hist": h, "macd_cross_up": hp <= 0 < h, "macd_cross_down": hp >= 0 > h,
        "atr_pct": round(atr(k) / px * 100, 2) if px else 0,
        "vol_ratio": round(v[-1] / vol_avg, 2) if vol_avg else 1,
        "hi": max(r[2] for r in k), "lo": min(r[3] for r in k),
        "swing_hi_20": max(r[2] for r in k[-20:]), "swing_lo_20": min(r[3] for r in k[-20:]),
    }


def _p(x: float | None) -> float | None:
    if x is None:
        return None
    return float(f"{x:.4g}") if abs(x) < 1000 else round(x, 1)


def coin_snapshot(sym: str, m: dict, kl: dict | None, perp: dict | None) -> dict:
    s = {"symbol": sym, "name": m.get("name"), "rank": m.get("market_cap_rank"),
         "price": _p(m.get("current_price")),
         "mcap_m": round((m.get("market_cap") or 0) / 1e6), "vol24_m": round((m.get("total_volume") or 0) / 1e6),
         "ch24": round(m.get("price_change_percentage_24h_in_currency") or 0, 1),
         "ch7d": round(m.get("price_change_percentage_7d_in_currency") or 0, 1),
         "ch30d": round(m.get("price_change_percentage_30d_in_currency") or 0, 1),
         "ath_dd": round(m.get("ath_change_percentage") or 0, 1)}
    if kl and len(kl.get("1d") or []) < 40 or kl and len(kl.get("4h") or []) < 40:
        kl = None  # новая монета: мало истории для индикаторов
    if kl:
        d, h4 = tf_stats(kl["1d"]), tf_stats(kl["4h"])
        px = kl["4h"][-1][4]
        s["price"] = _p(px)
        s["d1"] = {"rsi": d["rsi"], "trend": _trend(px, d), "atr%": d["atr_pct"], "vol_x": d["vol_ratio"],
                   "ema50": _p(d["ema50"]), "ema200": _p(d["ema200"]),
                   "macd": "cross_up" if d["macd_cross_up"] else "cross_down" if d["macd_cross_down"] else ("+" if d["macd_hist"] > 0 else "-"),
                   "hi20": _p(d["swing_hi_20"]), "lo20": _p(d["swing_lo_20"])}
        s["h4"] = {"rsi": h4["rsi"], "trend": _trend(px, h4), "atr%": h4["atr_pct"], "vol_x": h4["vol_ratio"],
                   "ema20": _p(h4["ema20"]), "ema50": _p(h4["ema50"]),
                   "macd": "cross_up" if h4["macd_cross_up"] else "cross_down" if h4["macd_cross_down"] else ("+" if h4["macd_hist"] > 0 else "-"),
                   "hi20": _p(h4["swing_hi_20"]), "lo20": _p(h4["swing_lo_20"])}
        s["_raw"] = {"d": d, "h4": h4, "px": px}
    if perp:
        s["perp"] = {"funding8h%": perp["funding_8h_pct"], "oi_m": round(perp["open_interest_usd"] / 1e6, 1),
                     "perp_vol_m": round(perp["perp_volume_24h_usd"] / 1e6, 1)}
        if perp.get("oi_change_pct") is not None:
            s["perp"]["oi_ch%"] = perp["oi_change_pct"]
            s["perp"]["oi_ch_hours"] = perp["oi_change_hours"]
    return s


def _is_stable(m: dict) -> bool:
    px = m.get("current_price") or 0
    return 0.97 < px < 1.03 and abs(m.get("price_change_percentage_30d_in_currency") or 0) < 3


def _trend(px: float, t: dict) -> str:
    e200 = t["ema200"] or t["ema50"]
    if px > t["ema20"] > t["ema50"] and px > e200:
        return "up"
    if px < t["ema20"] < t["ema50"] and px < e200:
        return "down"
    return "range"


def _struct_score(tags: list[str]) -> float:
    w = {"BOS": 3, "CHoCH": 3, "sweep": 3, "breakout": 2.5, "retest": 1.5, "fib golden": 2, "at support": 2,
         "at resistance": 2, "squeeze": 1}
    return sum(v for t in tags for k_, v in w.items() if k_ in t)


def screen(data: dict, cfg: dict) -> dict:
    u, per = cfg["universe"], cfg["screener"]["per_basket"]
    snaps = {}
    for m in data["markets"]:
        sym = m["symbol"].upper()
        if (m.get("total_volume") or 0) < u["min_volume_usd"] and sym not in u["always_include"]:
            continue
        if _is_stable(m):
            continue
        snaps[sym] = coin_snapshot(sym, m, data["klines"].get(data["pairs"].get(sym, "")), data["perps"].get(sym))

    # структура рынка (SMC, зоны, Фибо, пробои) — для всех монет со свечами
    struct, setups = {}, []
    btc = snaps.get("BTC")
    for sym, s in snaps.items():
        kl = data["klines"].get(data["pairs"].get(sym, ""))
        if not kl:
            continue
        try:
            st = structure.analyze(kl, btc, s)
        except Exception:
            st = None
        if st:
            st["signals"] = structure.signals(st)
            struct[sym] = st
            sc = _struct_score(st["signals"])
            if sc >= 4 and (s.get("vol24_m") or 0) >= 20:
                setups.append((sc + min((s.get("vol24_m") or 0) / 500, 2), sym))

    spot, swing, fut_l, fut_s, early = [], [], [], [], []
    for sym, s in snaps.items():
        r = s.get("_raw")
        if not r:
            continue
        d, h4, px = r["d"], r["h4"], r["px"]
        # SPOT LONG: здоровый дневной тренд + откат к EMA50, RSI без перегрева, крупная капа
        if d["ema200"] and px > d["ema200"] and d["ema50"] > d["ema200"] and (s["rank"] or 999) <= 100:
            dist = abs(px / d["ema50"] - 1) * 100
            if 38 <= d["rsi"] <= 62 and dist <= 10:
                spot.append((10 - dist + (60 - abs(d["rsi"] - 50)) / 10, sym))
        # SWING: импульс на 4h (тренд вверх, MACD, объём) ИЛИ перепроданность на 1d
        if _trend(px, h4) == "up" and 48 <= h4["rsi"] <= 68:
            swing.append((h4["vol_ratio"] + (2 if h4["macd_cross_up"] else 0) + (1 if _trend(px, d) == "up" else 0), sym))
        elif d["rsi"] <= 30:
            swing.append((35 - d["rsi"], sym))
        # FUTURES: перекосы funding + тренд (сквизы / перегрев)
        p = s.get("perp")
        if p and p["oi_m"] >= 5:
            f = p["funding8h%"]
            if f < -0.01 and _trend(px, h4) != "down":
                fut_l.append((-f * 100 + h4["vol_ratio"], sym))
            elif f > 0.03 and (h4["rsi"] >= 72 or _trend(px, h4) == "down"):
                fut_s.append((f * 100 + h4["rsi"] / 20, sym))
            elif _trend(px, h4) == "up" and h4["macd_cross_up"]:
                fut_l.append((h4["vol_ratio"], sym))
            elif _trend(px, h4) == "down" and h4["macd_cross_down"]:
                fut_s.append((h4["vol_ratio"], sym))
    # EARLY ALTS: трендовые на CoinGecko + сильный 7д рост у монет вне топ-100 с живым объёмом
    trending = {t["symbol"] for t in data["trending"]}
    for m in data["markets"]:
        sym = m["symbol"].upper()
        if _is_stable(m):
            continue
        rank, mc = m.get("market_cap_rank") or 999, m.get("market_cap") or 1
        turnover = (m.get("total_volume") or 0) / mc
        ch7 = m.get("price_change_percentage_7d_in_currency") or 0
        if (rank > 60 and turnover > 0.08 and ch7 > 10) or sym in trending:
            early.append((ch7 / 10 + turnover * 10 + (3 if sym in trending else 0), sym))
            if sym not in snaps:
                snaps[sym] = coin_snapshot(sym, m, None, data["perps"].get(sym))

    top = lambda xs, n=per: [s for _, s in sorted(xs, reverse=True)[:n]]
    baskets = {"spot_long": top(spot), "swing": top(swing),
               "futures": top(fut_l, (per + 1) // 2) + top(fut_s, per // 2), "early_alts": top(early),
               "structure_setups": top(setups, per + 2)}  # свежие события структуры: слом, вынос, пробой, зона
    chosen = set(u["always_include"]) | {s for b in baskets.values() for s in b}
    coins = {s: {k: v for k, v in snaps[s].items() if k != "_raw"} for s in chosen if s in snaps}
    for s in coins:
        if s in struct:
            coins[s]["structure"] = struct[s]
    for b, syms in baskets.items():
        for s in syms:
            coins[s].setdefault("baskets", []).append(b)
    table = [{k: v for k, v in s.items() if k != "_raw"} for s in snaps.values()]
    return {"baskets": baskets, "coins": coins, "table": table, "scanned": len(snaps)}


def market_context(data: dict, scr: dict) -> dict:
    btc = scr["coins"].get("BTC", {})
    return {"time_utc": data["ts"], "global": data["global"], "fear_greed": data["fear_greed"],
            "btc": {k: btc.get(k) for k in ("price", "ch24", "ch7d", "ch30d", "d1", "h4", "perp")},
            "top_chains_tvl": data["chains"][:8], "coins_scanned": scr["scanned"]}
