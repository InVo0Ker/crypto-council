"""Журнал сигналов: проверка по фактическим ценам и статистика точности."""
from __future__ import annotations

import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from collections import defaultdict
from pathlib import Path

from .collect import klines

FILE = Path(__file__).resolve().parent.parent / "data" / "signals.json"
H = 3600_000
TZ = ZoneInfo("Europe/Kyiv")


def kyiv_ms(s) -> int | None:
    """'YYYY-MM-DD HH:MM' по Киеву → мс; None если не распознано."""
    try:
        return int(datetime.strptime(str(s).strip()[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp() * 1000)
    except ValueError:
        return None


def pair_of(sym: str, px: float | None = None) -> str:
    """Источник свечей для учёта: живая пара Binance с похожей ценой, иначе Hyperliquid."""
    try:
        k = klines(f"{sym}USDT", "1h", 1)
        if k and time.time() * 1000 - k[-1][0] < 3 * H and (not px or abs(k[-1][4] / px - 1) < 0.15):
            return f"{sym}USDT"
    except Exception:
        pass
    return f"HL:{sym}"


def load() -> list[dict]:
    return json.loads(FILE.read_text()) if FILE.exists() else []


def save(sig: list[dict]):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(sig, ensure_ascii=False, indent=1))


def add(sig: list[dict], plan: list[dict], pairs: dict, horizons: dict, report_id: str):
    now = int(time.time() * 1000)
    for p in plan:
        sig.append({
            "id": f"{report_id}-{p['symbol']}-{p['action']}", "report_id": report_id, "created_ms": now, "checked_ms": now,
            "symbol": p["symbol"], "pair": pairs.get(p["symbol"]), "basket": p["basket"], "action": p["action"],
            "entry": p["entry"], "stop": p["stop"], "targets": p["targets"], "rr": p["rr"],
            "confidence": p.get("confidence"), "votes": p["votes_checked"],
            "expires_ms": now + horizons.get(p["basket"], 10) * 24 * H,
            "valid_until_ms": kyiv_ms(p.get("valid_until")), "when": p.get("when"), "entry_mode": p.get("entry_mode"),
            "trade_type": p.get("trade_type"), "quality": p.get("quality"),
            "setup": p.get("setup"), "confluence": p.get("confluence"), "votes_against": p.get("votes_against"),
            "votes_authors": p.get("votes_authors"), "filter_bypass": p.get("filter_bypass"), "hold_h": p.get("hold_h"), "hold_text": p.get("hold_text"),
            "status": "pending" if pairs.get(p["symbol"]) else "untracked", "events": []})


def risk0(s: dict) -> float:
    """Риск сделки (1R) — от стопа НА МОМЕНТ ВХОДА. Перенос стопа потом R не пересчитывает:
    иначе подтянутый стоп раздувает результат (+7R вместо +2R)."""
    return abs(s["entry_px"] - s.get("stop0", s["stop"])) or 1e-12


BE_AT_R = 1.0  # прошли +1R в нашу сторону → стоп в точку входа: прибыльная сделка больше не может стать убыточной


def breakeven(s: dict, best_px: float, t: int) -> bool:
    """Перенос стопа в безубыток, когда цена прошла BE_AT_R риска в нашу сторону (стоп только приближаем)."""
    sign = 1 if s["action"] == "long" else -1
    e = s["entry_px"]
    if sign * (best_px - e) >= BE_AT_R * risk0(s) and sign * (e - s["stop"]) > 0:
        s["events"].append([t, f"безубыток: стоп {s['stop']} → {e:.6g}"])
        s["stop"] = float(f"{e:.6g}")
        return True
    return False


LEVEL_TOL = 0.015  # уровни меняем, только если сдвиг больше 1.5% — мелкий шум ИИ не дёргает ордера


def _moved(old, new) -> bool:
    try:
        return abs(float(new) - float(old)) / abs(float(old)) > LEVEL_TOL
    except (TypeError, ValueError, ZeroDivisionError):
        return False


def reconcile(sig: list[dict], plan: list[dict], review: list[dict], prices: dict) -> list[dict]:
    """Сверка наших сделок с новым решением совета. Без объективной причины сделка остаётся в силе.
    Возвращает список решений для отчёта: {symbol, action, was, decision, reason, changes}."""
    now = int(time.time() * 1000)
    rv = {}
    for x in review:
        sym = str(x.get("symbol", "")).upper()
        rv.setdefault(sym, []).append(x)
    out = []
    for s in sig:
        if s["status"] not in ("pending", "active"):
            continue
        sym, act = s["symbol"], s["action"]
        cand = [x for x in rv.get(sym, []) if x.get("action") in (None, act)]
        r = next((x for x in cand if x.get("was") == "trade"), cand[0] if cand else None)
        st, reason = (r or {}).get("status"), str((r or {}).get("reason") or "").strip()
        newp = next((p for p in plan if p["symbol"] == sym and p["action"] == act), None)
        d = {"symbol": sym, "action": act, "was": s["status"], "trade_type": s.get("trade_type"),
             "basket": s.get("basket"), "decision": "в силе", "reason": reason, "changes": []}
        if st in ("отменена", "закрыть") and len(reason) >= 15:  # без внятной причины не отменяем
            px = prices.get(sym) or s.get("last_px")
            if s["status"] == "pending":
                s.update(status="cancelled", closed_ms=now, cancel_reason=reason)
                s["events"].append([now, "отменена советом"])
                d["decision"] = "отменена"
            elif px:
                sign = 1 if act == "long" else -1
                risk_ = risk0(s)
                s.update(status="closed", closed_ms=now, last_px=px, cancel_reason=reason,
                         r=round(sign * (px - s["entry_px"]) / risk_, 2))
                s["events"].append([now, "закрыта советом"])
                d.update(decision="закрыть", exit_px=px, r=s["r"])
        elif newp:
            ch = []
            sign = 1 if act == "long" else -1
            # стоп: у заявки — при заметном сдвиге; у открытой позиции — только ближе (уменьшаем риск), не шире
            if _moved(s["stop"], newp["stop"]) and (s["status"] == "pending" or sign * (newp["stop"] - s["stop"]) > 0):
                ch.append(f"стоп {s['stop']} → {newp['stop']}"); s["stop"] = newp["stop"]
            if _moved(s["targets"][0], newp["targets"][0]):
                ch.append(f"цели {'/'.join(map(str, s['targets']))} → {'/'.join(map(str, newp['targets']))}"); s["targets"] = newp["targets"]
            if s["status"] == "pending":
                if _moved(min(s["entry"]), min(newp["entry"])) or _moved(max(s["entry"]), max(newp["entry"])):
                    ch.append(f"вход {s['entry'][0]}–{s['entry'][1]} → {newp['entry'][0]}–{newp['entry'][1]}"); s["entry"] = newp["entry"]
                vu = kyiv_ms(newp.get("valid_until"))
                if vu and vu != s.get("valid_until_ms"):
                    s["valid_until_ms"] = vu
                s["when"] = newp.get("when") or s.get("when")
            if ch:
                s["events"].append([now, "изменена: " + "; ".join(ch)])
                d.update(decision="изменена", changes=ch)
        elif st in ("отменена", "закрыть"):
            d["reason"] = "совет предложил отменить, но без внятной причины — держим по плану"
        out.append(d)
    return out


def update(sig: list[dict]) -> list[dict]:
    """Прогоняет открытые сигналы по часовым свечам. Возвращает список изменений для отчёта."""
    changes, now = [], int(time.time() * 1000)
    for s in sig:
        if s["status"] not in ("pending", "active"):
            continue
        try:
            ks = klines(s["pair"], "1h", 1000, start_ms=s["checked_ms"])
        except Exception:
            continue
        lo_e, hi_e = min(s["entry"]), max(s["entry"])
        sign = 1 if s["action"] == "long" else -1
        for t, _o, hi, lo, close, _v in ks:
            if s["status"] == "pending" and not s.get("valid_until_ms") and t > s["expires_ms"]:
                break
            if s["status"] == "pending" and s.get("valid_until_ms") and t > s["valid_until_ms"]:
                s["status"] = "expired"; s["events"].append([t, "время вышло"]); break
            if s["status"] == "pending" and lo <= hi_e and hi >= lo_e:
                s["status"], s["entry_px"] = "active", (lo_e + hi_e) / 2
                s["entry_ms"], s["stop0"] = t, s["stop"]
                s["exit_by_ms"] = t + (s.get("hold_h") or 240) * H
                s["events"].append([t, "вход"])
            if s["status"] == "active" and t > s.get("exit_by_ms", s["expires_ms"]):
                risk = risk0(s)
                s.update(status="timeout", r=round(sign * (s.get("last_px", s["entry_px"]) - s["entry_px"]) / risk, 2), closed_ms=t)
                s["events"].append([t, "время сделки вышло"]); break
            if s["status"] == "active":
                risk = risk0(s)
                if (sign == 1 and lo <= s["stop"]) or (sign == -1 and hi >= s["stop"]):
                    s.update(status="stopped", r=round(sign * (s["stop"] - s["entry_px"]) / risk, 2), closed_ms=t); s["events"].append([t, "стоп"]); break
                if (sign == 1 and hi >= s["targets"][0]) or (sign == -1 and lo <= s["targets"][0]):
                    s.update(status="tp", r=round(abs(s["targets"][0] - s["entry_px"]) / risk, 2), closed_ms=t)
                    s["events"].append([t, "цель 1"]); break
                breakeven(s, hi if sign == 1 else lo, t)
            s["last_px"] = close
        if ks:
            s["checked_ms"] = ks[-1][0] + H
        if s["status"] == "pending" and now > (s.get("valid_until_ms") or s["expires_ms"]):
            s["status"] = "expired"; s["events"].append([now, "время вышло"])
        if s["status"] == "active" and now > s.get("exit_by_ms", s["expires_ms"]):
            risk = risk0(s)
            s.update(status="timeout", r=round(sign * (s.get("last_px", s["entry_px"]) - s["entry_px"]) / risk, 2), closed_ms=now)
            s["events"].append([now, "время сделки вышло"])
        if s["events"] and s["events"][-1][0] >= now - 13 * H or s["status"] in ("expired", "timeout"):
            changes.append(s)
    return changes


def balance(sig: list[dict], deposit: float, risk_pct: float) -> dict:
    """Депозит с учётом закрытых сделок: риск % от текущего баланса на каждую сделку (как на сайте)."""
    bal, n = deposit, 0
    for s in sorted((x for x in sig if x.get("r") is not None), key=lambda x: x.get("closed_ms") or 0):
        bal += bal * risk_pct / 100 * s["r"]; n += 1
    return {"balance": round(bal, 2), "pnl": round(bal - deposit, 2), "closed": n, "risk_usd": round(bal * risk_pct / 100, 2)}


def stats(sig: list[dict], days: int = 30) -> dict:
    cutoff = int(time.time() * 1000) - days * 24 * H
    done = [s for s in sig if s.get("r") is not None and s["created_ms"] >= cutoff]
    if not done:
        return {}

    def agg(rows):
        wins = sum(1 for r in rows if r["r"] > 0)
        return {"n": len(rows), "winrate%": round(wins / len(rows) * 100), "avg_R": round(sum(r["r"] for r in rows) / len(rows), 2)}
    by_b, by_a, by_s = defaultdict(list), defaultdict(list), defaultdict(list)
    for s in done:
        by_b[s["basket"]].append(s)
        if s.get("setup"):
            by_s[s["setup"]].append(s)
        for a in s["votes"]:
            by_a[a].append(s)
    return {"days": days, "all": agg(done), "by_basket": {k: agg(v) for k, v in by_b.items()},
            "by_agent": {k: agg(v) for k, v in by_a.items()}, "by_setup": {k: agg(v) for k, v in by_s.items()},
            "open": sum(1 for s in sig if s["status"] in ("pending", "active"))}
