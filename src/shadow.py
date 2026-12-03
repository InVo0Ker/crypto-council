"""Теневой учёт фильтров: сделки, которые совет одобрил, но отсеял жёсткий фильтр, ведём «на бумаге»
по тем же правилам, что и настоящие (вход по зоне, стоп, цель 1, время). Так видно, сколько фильтр
спас и сколько срезал. Фильтр сам отключается, если отсеянные сделки стабильно в плюсе, и включается
обратно, если без него сделки этого типа уходят в минус."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import track

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "shadow.json"
STATE = ROOT / "data" / "filters.json"
NAMES = {"btc": "фильтр BTC", "stop_atr": "мин. стоп от ATR"}


def load() -> list[dict]:
    return json.loads(FILE.read_text()) if FILE.exists() else []


def save(sh: list[dict]):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(sh, ensure_ascii=False, indent=1))


def evaluate(sig: list[dict], sh: list[dict], cfg: dict) -> dict:
    """Состояние каждого фильтра по последним закрытым сделкам его типа:
    теневые (отсеянные, пока фильтр включён) + настоящие (взятые в обход, пока он выключен).
    Гистерезис: выключаем при среднем R ≥ off_if_avg_r, включаем обратно при среднем R < on_if_avg_r."""
    c = cfg.get("shadow") or {}
    min_n, win = c.get("min_trades", 10), c.get("window", 20)
    off_r, on_r = c.get("off_if_avg_r", 0.3), c.get("on_if_avg_r", 0.0)
    prev = json.loads(STATE.read_text()) if STATE.exists() else {}
    out = {}
    for code, name in NAMES.items():
        rows = [s for s in sh if code in (s.get("filtered_by") or []) and s.get("r") is not None]
        rows += [s for s in sig if code in (s.get("filter_bypass") or []) and s.get("r") is not None]
        rows = sorted(rows, key=lambda s: s.get("closed_ms") or 0)[-win:]
        n = len(rows)
        avg = round(sum(s["r"] for s in rows) / n, 2) if n else None
        was_on = (prev.get(code) or {}).get("on", True)
        on = was_on
        if n >= min_n and was_on and avg >= off_r:
            on = False
        elif n >= min_n and not was_on and avg < on_r:
            on = True
        out[code] = {"name": name, "on": on, "n": n, "avg_R": avg, "changed": on != was_on,
                     "wins": sum(1 for s in rows if s["r"] > 0),
                     "open": sum(1 for s in sh if code in (s.get("filtered_by") or []) and s["status"] in ("pending", "active")),
                     "total": sum(1 for s in sh if code in (s.get("filtered_by") or []))}
    return out


def save_state(state: dict):
    STATE.write_text(json.dumps({k: {"on": v["on"], "n": v["n"], "avg_R": v["avg_R"], "ts": int(time.time())}
                                 for k, v in state.items()}, ensure_ascii=False, indent=1))


def add(sh: list[dict], rejected: list[dict], pairs: dict, cfg: dict, rid: str) -> int:
    """В тень — только отсеянные ИСКЛЮЧИТЕЛЬНО фильтрами и прошедшие порог качества новой сделки."""
    min_q = (cfg.get("portfolio") or {}).get("min_quality", 68)
    live = {(s["symbol"], s["action"]) for s in sh if s["status"] in ("pending", "active")}
    new = [x for x in rejected if x.get("shadow") and (x.get("quality") or 0) >= min_q
           and (x["symbol"], x["action"]) not in live]
    n0 = len(sh)
    track.add(sh, new, pairs, cfg["tracking"]["horizon_days"], rid)
    for s, x in zip(sh[n0:], new):
        s["filtered_by"] = x.get("filtered_by")
        s["reject"] = x.get("reject")
    return len(new)
