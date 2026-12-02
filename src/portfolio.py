"""Качество сделки и лимиты портфеля: берём только лучшие сетапы, а не всё подряд.

Оценка качества 0–100 (считает код, по объективным цифрам):
  35% уверенность совета (сглаженная) · 20% консенсус (доля ИИ «за») · 15% R:R
  20% тренд по направлению сделки (1D и 4H) · 10% ликвидность (объём за сутки)
Минус за лонг альта в режиме risk-off.
Плюс за совпадение стратегий (до +6 за стратегии ИИ «за», до +4 за подтверждения), минус 4 за каждого ИИ «против» (до −12),
± до 6 по реальной статистике сетапа (от 5 закрытых сделок).

Лимиты портфеля (config.yaml → portfolio):
  max_open — всего сделок (позиции + заявки), max_same_side — в одну сторону,
  max_new — новых за один отчёт, min_quality — порог качества для новой сделки.
Открытые позиции лимитом не режем никогда. Если заявок больше лимита — снимаем самые слабые (с причиной).
"""
from __future__ import annotations

TREND = {"up": 100, "range": 55, "down": 15}


SETUP_STATS: dict = {}  # заполняет main: {setup: {"n": закрытых, "avg_r": средний R}}


def quality(p: dict, coin: dict | None, n_agents: int, regime: str | None) -> int:
    coin = coin or {}
    conf = float(p.get("confidence") or 0)
    # консенсус: нашёл сам — 1 голос, согласился в критике — 0.5 (согласиться легче, чем найти)
    allv = len(p.get("votes_checked") or p.get("votes") or [])
    auth = len(p.get("votes_authors") or []) if p.get("votes_authors") is not None else allv
    cons = min(100, 100 * (auth + 0.5 * max(allv - auth, 0)) / max(n_agents, 1))
    rr = min(float(p.get("rr") or 0) / 3, 1) * 100
    d1, h4 = (coin.get("d1") or {}).get("trend"), (coin.get("h4") or {}).get("trend")
    t = [TREND.get(x, 55) for x in (d1, h4)]
    if p.get("action") == "short":
        t = [100 - x for x in t]
    trend = 0.6 * t[0] + 0.4 * t[1]
    vol = float(coin.get("vol24_m") or 0)
    liq = 100 if vol >= 100 else 75 if vol >= 30 else 45 if vol >= 10 else 20
    q = 0.35 * conf + 0.20 * cons + 0.15 * rr + 0.20 * trend + 0.10 * liq
    if regime == "risk_off" and p.get("action") == "long" and p.get("symbol") not in ("BTC",):
        q -= 5
    # совпадение стратегий: каждая независимая стратегия ИИ «за» и каждое подтверждение по данным — плюс
    q += min(len(p.get("lenses") or []), 4) * 1.5 + min(len(p.get("confluence") or []), 4) * 1
    q -= min(len(p.get("votes_against") or []), 3) * 4  # обоснованные возражения коллег — минус
    st = SETUP_STATS.get(p.get("setup"))
    if st and st["n"] >= 5:  # сетап сам себя показал на наших сделках
        q += max(-6, min(6, st["avg_r"] * 6))
    return max(0, min(100, round(q)))


def select(plan: list[dict], sig: list[dict], coins: dict, n_agents: int, regime: str | None, cfg: dict):
    """Возвращает (plan_ok, rejected_more, cancels).
    cancels — заявки из журнала, которые снимаем ради лимита: [{symbol, action, reason}]."""
    pc = cfg.get("portfolio") or {}
    max_open, max_side = pc.get("max_open", 5), pc.get("max_same_side", 4)
    max_new, min_q = pc.get("max_new", 15), pc.get("min_quality", 68)
    hold_q = pc.get("hold_min_quality", 60)

    for p in plan:
        p["quality"] = quality(p, coins.get(p["symbol"]), n_agents, regime)
    by_key = {(p["symbol"], p["action"]): p for p in plan}

    active = [s for s in sig if s["status"] == "active"]
    pending = [s for s in sig if s["status"] == "pending"]
    for s in pending + active:  # свежая оценка, если совет снова дал эту сделку
        k = (s["symbol"], s["action"])
        if k in by_key:
            s["quality"] = by_key[k]["quality"]

    side = {"long": 0, "short": 0}
    for s in active:
        side[s["action"]] = side.get(s["action"], 0) + 1
    slots = max_open - len(active)

    # кандидаты на свободные места: уже стоящие заявки (+5 за стабильность) и новые сделки
    held_keys = {(s["symbol"], s["action"]) for s in pending + active}
    new = [p for p in plan if (p["symbol"], p["action"]) not in held_keys]
    cand = [("old", s, (s.get("quality") or 0) + 5) for s in pending] + [("new", p, p["quality"]) for p in new]
    cand.sort(key=lambda x: -x[2])

    keep_new, rejected, cancels, n_new, taken = [], [], [], 0, 0
    for kind, x, q in cand:
        sd = x["action"]
        reason = None
        if kind == "new" and x["quality"] < min_q:
            reason = f"качество {x['quality']} < {min_q}"
        elif kind == "old" and x.get("quality") is not None and x["quality"] < hold_q:
            reason = f"качество упало до {x['quality']} (держим заявки от {hold_q})"
        elif taken >= slots:
            reason = "@SLOTS@"
        elif side.get(sd, 0) >= max_side:
            reason = f"лимит {max_side} сделок в {'лонг' if sd == 'long' else 'шорт'}"
        elif kind == "new" and n_new >= max_new:
            reason = f"не больше {max_new} новых сделок за отчёт"
        if reason:
            if kind == "new":
                rejected.append({**x, "reject": reason})
            else:
                cancels.append({"symbol": x["symbol"], "action": sd,
                                "reason": f"Снимаем ради качества портфеля: {reason}; качество заявки {x.get('quality') or '?'}."})
            continue
        taken += 1
        side[sd] = side.get(sd, 0) + 1
        if kind == "new":
            keep_new.append(x)
            n_new += 1
    kept_q = [q - (5 if k == "old" else 0) for k, x, q in cand if x is not None and any(x is y for y in keep_new)
              or (k == "old" and (x["symbol"], x["action"]) not in {(c["symbol"], c["action"]) for c in cancels})]
    floor = min(kept_q) if kept_q else None
    slot_txt = f"портфель полный ({max_open} сделок, у каждой качество ≥ {floor})" if floor is not None else f"портфель полный ({max_open} сделок)"
    for x in rejected:
        x["reject"] = x["reject"].replace("@SLOTS@", slot_txt)
    for c in cancels:
        c["reason"] = c["reason"].replace("@SLOTS@", slot_txt)
    drop = {(c["symbol"], c["action"]) for c in cancels}
    plan_ok = [p for p in plan if (p["symbol"], p["action"]) in held_keys - drop] + keep_new
    plan_ok.sort(key=lambda p: -p["quality"])
    return plan_ok, rejected, cancels


def summary(sig: list[dict], cfg: dict) -> dict:
    pc = cfg.get("portfolio") or {}
    act = [s for s in sig if s["status"] == "active"]
    pend = [s for s in sig if s["status"] == "pending"]
    return {"active": len(act), "pending": len(pend), "max_open": pc.get("max_open", 5),
            "longs": sum(s["action"] == "long" for s in act + pend), "shorts": sum(s["action"] == "short" for s in act + pend)}
