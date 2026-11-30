"""Жёсткие риск-правила кода поверх решения судьи."""
from __future__ import annotations


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def count_votes(final_ideas: dict, symbol: str, action: str) -> list[str]:
    return [n for n, ideas in final_ideas.items()
            if any(str(i.get("symbol", "")).upper() == symbol and i.get("action") == action for i in ideas)]


def apply(plan: list[dict], council: dict, coins: dict, cfg: dict) -> tuple[list[dict], list[dict]]:
    r = cfg["risk"]
    ok, rejected = [], []
    for p in plan or []:
        sym = str(p.get("symbol", "")).upper()
        act, basket = p.get("action"), p.get("basket", "swing")
        entry = [_num(x) for x in (p.get("entry") or [])][:2]
        stop, tps = _num(p.get("stop")), [t for t in (_num(x) for x in p.get("targets") or []) if t]
        why = []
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
        if rr < r["min_rr"] - 0.05:
            why.append(f"R:R {rr:.1f} < {r['min_rr']}")
        if stop_pct > r["max_stop_pct"].get(basket, 15) + 0.1:
            why.append(f"стоп {stop_pct:.1f}% слишком широкий для {basket}")
        conf = _num(p.get("confidence")) or 0
        if conf < r["min_confidence"]:
            why.append(f"уверенность {conf:.0f} < {r['min_confidence']}")
        votes = count_votes(council["final_ideas"], sym, act)
        if len(votes) < council["min_votes"]:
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
                "position_pct_of_deposit": round(min(pos_pct, 100 * lev), 1)}
        if why:
            rejected.append({**item, "reject": "; ".join(why)})
        else:
            ok.append(item)
    ok.sort(key=lambda x: (-(len(x["votes_checked"])), -(_num(x.get("confidence")) or 0)))
    return ok, rejected
