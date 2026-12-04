"""Жёсткие риск-правила кода поверх решения судьи."""
from __future__ import annotations


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


import time
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Kyiv")


def _hold_text(h: int) -> str:
    return f"{h} ч" if h < 48 else f"{round(h / 24)} дн"


def timing(items: list[dict], cfg: dict) -> None:
    """Срок заявки и максимальное время в сделке по типу сделки. Пишет valid_until, hold_h, hold_text, entry_window_text."""
    from .deliver import trade_type
    t = cfg.get("timing") or {}
    now = time.time()
    for p in items:
        tt = trade_type(p)
        p["trade_type"] = tt
        win = t.get("entry_window_h", {}).get(tt, 72)
        hold = t.get("max_hold_h", {}).get(tt, 240)
        cap = now + win * 3600
        ai = None
        try:
            ai = datetime.strptime(str(p.get("valid_until") or "")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()
        except ValueError:
            pass
        dl = min(ai, cap) if ai and ai > now else cap
        p["valid_until"] = datetime.fromtimestamp(dl, TZ).strftime("%Y-%m-%d %H:%M")
        p["hold_h"], p["hold_text"] = hold, _hold_text(hold)


def as_list(x) -> list[str]:
    """ИИ иногда присылают строку или объекты вместо списка строк."""
    if not x:
        return []
    if isinstance(x, str):
        return [x]
    if isinstance(x, list):
        return [v if isinstance(v, str) else " ".join(str(t) for t in v.values()) if isinstance(v, dict) else str(v) for v in x]
    return [str(x)]


def btc_filter(coins: dict, off: bool = False) -> dict:
    """Фильтр рынка по BTC: альты ходят за биткоином, поэтому против его тренда новые сделки по альтам не открываем.
    Медвежий BTC: 4h тренд вниз ИЛИ (дневка вниз и 4h не вверх) → блок новых лонгов альтов. Бычий — зеркально для шортов."""
    b = coins.get("BTC") or {}
    d, h = (b.get("d1") or {}).get("trend"), (b.get("h4") or {}).get("trend")
    if not d or not h:
        return {"block": None, "why": "нет данных BTC"}
    if off:
        return {"block": None, "why": f"фильтр BTC выключен автоматически: по теневому учёту отсеянные сделки были в плюсе (дневка {d}, 4h {h})"}
    if h == "down" or (d == "down" and h != "up"):
        return {"block": "long", "why": f"BTC против лонгов (дневка {d}, 4h {h}) — новые лонги альтов не открываем"}
    if h == "up" or (d == "up" and h != "down"):
        return {"block": "short", "why": f"BTC против шортов (дневка {d}, 4h {h}) — новые шорты альтов не открываем"}
    return {"block": None, "why": f"BTC нейтрален (дневка {d}, 4h {h})"}


def filter_watchlist(wl: list | None, coins: dict, log=print) -> list[dict]:
    """Триггер, уже выполненный на текущей цене, ложный: сработал бы на первой же свече (случай ALGO)."""
    out = []
    for w in wl or []:
        px, d = (coins.get(str(w.get("symbol", "")).upper()) or {}).get("price"), w.get("direction")
        lvl = _num(w.get("level"))
        if px and lvl and (d == "above" and px >= lvl or d == "below" and px <= lvl):
            log(f"  watchlist {w.get('symbol')}: условие «{d} {lvl}» уже выполнено (цена {px}) — убрано")
            continue
        out.append(w)
    return out


def min_stop_atr(p: dict, r: dict) -> float:
    from .deliver import trade_type
    return (r.get("min_stop_atr") or {}).get(trade_type(p), 1.2)


def count_votes(final_ideas: dict, symbol: str, action: str) -> list[str]:
    return [n for n, ideas in final_ideas.items()
            if any(str(i.get("symbol", "")).upper() == symbol and i.get("action") == action for i in ideas)]


def smooth_conf(judge_conf, council: dict, voters: list[str], symbol: str, action: str) -> int:
    """Итоговая уверенность = середина между судьёй и медианой голосовавших ИИ (гасит случайный разброс)."""
    xs = sorted(c for n in voters for i in council["final_ideas"].get(n) or []
                if str(i.get("symbol", "")).upper() == symbol and i.get("action") == action
                and (c := _num(i.get("confidence"))) is not None)
    if not xs:
        return round(judge_conf)
    med = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
    return round((judge_conf + med) / 2)


def apply(plan: list[dict], council: dict, coins: dict, cfg: dict, held: set | None = None,
          off: set | None = None) -> tuple[list[dict], list[dict]]:
    """held — (symbol, action) уже одобренных сделок из журнала: для них мягкие пороги удержания.
    off — фильтры, выключенные теневым учётом ("btc", "stop_atr"): сделку берём, но помечаем filter_bypass."""
    off = off or set()
    r, held = cfg["risk"], held or set()
    ok, rejected = [], []
    bf = btc_filter(coins)  # всегда считаем: при выключенном фильтре помечаем обход
    for p in plan or []:
        sym = str(p.get("symbol", "")).upper()
        act, basket = p.get("action"), p.get("basket", "swing")
        if basket not in ("spot_long", "swing", "futures", "early_alts"):  # ИИ мог вписать список кандидатов как корзину
            tt = p.get("trade_type")
            basket = "spot_long" if tt == "spot" or p.get("market") == "spot" and act == "long" else "futures" if tt in ("scalp", "intraday") or act == "short" else "swing"
            p = {**p, "basket": basket}
        entry = [_num(x) for x in (p.get("entry") or [])][:2]
        stop, tps = _num(p.get("stop")), [t for t in (_num(x) for x in p.get("targets") or []) if t]
        why, flt = [], []  # flt — отсевы жёсткими фильтрами (код, текст): их ведём в теневом учёте
        if act not in ("long", "short") or not entry or None in entry or not stop or not tps:
            rejected.append({**p, "reject": "неполные уровни"}); continue
        mid = sum(entry) / len(entry)
        px = (coins.get(sym) or {}).get("price")
        if px and abs(mid / px - 1) > 0.25:
            why.append(f"вход далеко от цены ({px})")
        sign = 1 if act == "long" else -1
        if sign * (mid - stop) <= 0 or sign * (tps[0] - mid) <= 0:
            rejected.append({**p, "reject": "стоп/цели с неправильной стороны"}); continue
        stop_pct = abs(mid - stop) / mid * 100
        rr = abs(tps[0] - mid) / abs(mid - stop)
        is_held = (sym, act) in held
        min_rr = r.get("hold_min_rr", r["min_rr"]) if is_held else r["min_rr"]
        min_conf = r.get("hold_min_confidence", r["min_confidence"]) if is_held else r["min_confidence"]
        if rr < min_rr - 0.05:
            why.append(f"R:R {rr:.1f} < {min_rr}")
        if stop_pct > r["max_stop_pct"].get(basket, 15) + 0.1:
            why.append(f"стоп {stop_pct:.1f}% слишком широкий для {basket}")
        atr4 = _num(((coins.get(sym) or {}).get("h4") or {}).get("atr%"))
        k_atr = min_stop_atr(p, r)
        if atr4 and not is_held and stop_pct < k_atr * atr4 - 0.05:
            flt.append(("stop_atr", f"стоп {stop_pct:.1f}% в шуме: меньше {k_atr}×ATR 4h ({k_atr * atr4:.1f}%)"))
        if bf["block"] == act and sym != "BTC" and not is_held:
            flt.append(("btc", bf["why"]))
        sup = (council.get("support") or {}).get(f"{sym}|{act}") or {}
        votes = sup.get("for") or count_votes(council["final_ideas"], sym, act)
        judge_conf = _num(p.get("confidence")) or 0
        conf = smooth_conf(judge_conf, council, votes, sym, act)
        p = {**p, "confidence": conf, "confidence_judge": judge_conf, "held": is_held}
        if conf < min_conf:
            why.append(f"уверенность {conf:.0f} < {min_conf}")
        if len(votes) < council["min_votes"] and not is_held:
            why.append(f"голосов {len(votes)} < {council['min_votes']}")
        if act == "short" and basket in ("spot_long", "early_alts"):
            why.append("шорт в спотовой корзине")
        # размер позиции: риск % депозита / дистанция стопа
        pos_pct = r["deposit_risk_pct"] / stop_pct * 100
        lev = 1
        if basket == "futures":
            lev = max(1, min(r["max_leverage"], int(_num(p.get("leverage")) or 1)))
        elif pos_pct > 100:
            pos_pct = 100
        item = {**p, "symbol": sym, "entry": entry, "stop": stop, "targets": tps, "leverage": lev,
                "rr": round(rr, 2), "stop_pct": round(stop_pct, 2), "votes_checked": votes,
                "votes_against": sup.get("against") or [], "votes_authors": sup.get("authors") or votes, "lenses": sup.get("lenses") or [],
                "setup": str(p.get("setup") or (sup.get("setups") or [""])[0] or "").strip() or None,
                "confluence": (as_list(p.get("confluence")) or as_list(sup.get("confluence")))[:6],
                "position_pct_of_deposit": round(min(pos_pct, 100 * lev), 1)}
        hard = [(c, t) for c, t in flt if c not in off]
        bypass = [c for c, _ in flt if c in off]
        if bypass:
            item["filter_bypass"] = bypass
        if why or hard:
            # теневая сделка: всё остальное в порядке, отсеял только фильтр
            rejected.append({**item, "reject": "; ".join(why + [t for _, t in hard]),
                             "filtered_by": [c for c, _ in hard] or None, "shadow": bool(hard) and not why})
        else:
            ok.append(item)
    ok.sort(key=lambda x: (-(len(x["votes_checked"])), -(_num(x.get("confidence")) or 0)))
    return ok, rejected
