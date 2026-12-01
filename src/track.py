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


def load() -> list[dict]:
    return json.loads(FILE.read_text()) if FILE.exists() else []


def save(sig: list[dict]):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(sig, ensure_ascii=False, indent=1))


def add(sig: list[dict], plan: list[dict], pairs: dict, horizons: dict, report_id: str):
    now = int(time.time() * 1000)
    for p in plan:
        sig.append({
            "id": f"{report_id}-{p['symbol']}-{p['action']}", "created_ms": now, "checked_ms": now,
            "symbol": p["symbol"], "pair": pairs.get(p["symbol"]), "basket": p["basket"], "action": p["action"],
            "entry": p["entry"], "stop": p["stop"], "targets": p["targets"], "rr": p["rr"],
            "confidence": p.get("confidence"), "votes": p["votes_checked"],
            "expires_ms": now + horizons.get(p["basket"], 10) * 24 * H,
            "valid_until_ms": kyiv_ms(p.get("valid_until")), "when": p.get("when"), "entry_mode": p.get("entry_mode"),
            "trade_type": p.get("trade_type"), "hold_h": p.get("hold_h"), "hold_text": p.get("hold_text"),
            "status": "pending" if pairs.get(p["symbol"]) else "untracked", "events": []})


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
                s["entry_ms"] = t
                s["exit_by_ms"] = t + (s.get("hold_h") or 240) * H
                s["events"].append([t, "вход"])
            if s["status"] == "active" and t > s.get("exit_by_ms", s["expires_ms"]):
                risk = abs(s["entry_px"] - s["stop"])
                s.update(status="timeout", r=round(sign * (s.get("last_px", s["entry_px"]) - s["entry_px"]) / risk, 2), closed_ms=t)
                s["events"].append([t, "время сделки вышло"]); break
            if s["status"] == "active":
                risk = abs(s["entry_px"] - s["stop"])
                if (sign == 1 and lo <= s["stop"]) or (sign == -1 and hi >= s["stop"]):
                    s.update(status="stopped", r=-1.0, closed_ms=t); s["events"].append([t, "стоп"]); break
                if (sign == 1 and hi >= s["targets"][0]) or (sign == -1 and lo <= s["targets"][0]):
                    s.update(status="tp", r=round(abs(s["targets"][0] - s["entry_px"]) / risk, 2), closed_ms=t)
                    s["events"].append([t, "цель 1"]); break
            s["last_px"] = close
        if ks:
            s["checked_ms"] = ks[-1][0] + H
        if s["status"] == "pending" and now > (s.get("valid_until_ms") or s["expires_ms"]):
            s["status"] = "expired"; s["events"].append([now, "время вышло"])
        if s["status"] == "active" and now > s.get("exit_by_ms", s["expires_ms"]):
            risk = abs(s["entry_px"] - s["stop"])
            s.update(status="timeout", r=round(sign * (s.get("last_px", s["entry_px"]) - s["entry_px"]) / risk, 2), closed_ms=now)
            s["events"].append([now, "время сделки вышло"])
        if s["events"] and s["events"][-1][0] >= now - 13 * H or s["status"] in ("expired", "timeout"):
            changes.append(s)
    return changes


def stats(sig: list[dict], days: int = 30) -> dict:
    cutoff = int(time.time() * 1000) - days * 24 * H
    done = [s for s in sig if s.get("r") is not None and s["created_ms"] >= cutoff]
    if not done:
        return {}

    def agg(rows):
        wins = sum(1 for r in rows if r["r"] > 0)
        return {"n": len(rows), "winrate%": round(wins / len(rows) * 100), "avg_R": round(sum(r["r"] for r in rows) / len(rows), 2)}
    by_b, by_a = defaultdict(list), defaultdict(list)
    for s in done:
        by_b[s["basket"]].append(s)
        for a in s["votes"]:
            by_a[a].append(s)
    return {"days": days, "all": agg(done), "by_basket": {k: agg(v) for k, v in by_b.items()},
            "by_agent": {k: agg(v) for k, v in by_a.items()},
            "open": sum(1 for s in sig if s["status"] in ("pending", "active"))}
