"""Самопроверка после каждого прогона: журнал, данные и план не должны противоречить друг другу.
Безопасные ошибки учёта исправляет сама (нет stop0, неверный R), остальное присылает в Telegram,
чтобы ошибка не жила незамеченной. Запуск вручную: python -m src.audit"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from . import track

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "audit.json"
H = 3600_000
LIVE = ("pending", "active")
STATUSES = {"pending", "active", "tp", "stopped", "timeout", "closed", "expired", "cancelled", "untracked"}


def _r_expected(s: dict) -> float | None:
    sign = 1 if s["action"] == "long" else -1
    R = track.risk0(s)
    if s["status"] == "tp":
        return round(abs(s["targets"][0] - s["entry_px"]) / R, 2)
    if s["status"] == "stopped":
        return round(sign * (s["stop"] - s["entry_px"]) / R, 2)
    return None  # timeout/closed — по цене закрытия, её не перепроверить


def journal(sig: list[dict], fix: bool = True, online: bool = True) -> tuple[list[str], list[str]]:
    """(проблемы, исправления) по журналу сделок."""
    probs, fixed, now = [], [], int(time.time() * 1000)
    seen = {}
    for s in sig:
        n = f"{s.get('symbol')} {s.get('action')} ({s.get('id')})"
        st, act = s.get("status"), s.get("action")
        if st not in STATUSES:
            probs.append(f"{n}: неизвестный статус {st}"); continue
        if act not in ("long", "short"):
            probs.append(f"{n}: нет направления"); continue
        try:
            lo_e, hi_e, stop, t1 = min(s["entry"]), max(s["entry"]), float(s["stop"]), float(s["targets"][0])
        except (KeyError, TypeError, ValueError, IndexError):
            probs.append(f"{n}: неполные уровни"); continue
        sign = 1 if act == "long" else -1
        e_px = s.get("entry_px")
        if st in LIVE or st in ("tp", "stopped", "timeout", "closed"):
            ref = e_px if e_px else (lo_e + hi_e) / 2
            if sign * (t1 - ref) <= 0:
                probs.append(f"{n}: цель 1 {t1} не по ту сторону от входа {ref}")
            stop0 = s.get("stop0", stop)
            if sign * (ref - stop0) <= 0:
                probs.append(f"{n}: стоп {stop0} не по ту сторону от входа {ref}")
        if e_px:
            if "stop0" not in s:
                if fix:
                    s["stop0"] = stop
                    fixed.append(f"{n}: записан стоп на момент входа {stop}")
            elif sign * (stop - s["stop0"]) < -1e-12:
                probs.append(f"{n}: стоп отодвинут дальше от входа ({s['stop0']} → {stop}) — так нельзя")
        if s.get("r") is not None and e_px:
            exp = _r_expected(s)
            if exp is not None and abs(exp - s["r"]) > 0.02:
                if fix:
                    fixed.append(f"{n}: R {s['r']} → {exp} (от стопа на момент входа)")
                    s["r"] = exp
                else:
                    probs.append(f"{n}: R {s['r']}, а должно быть {exp}")
            if abs(s["r"]) > 15:
                probs.append(f"{n}: подозрительный R {s['r']}")
        if st in LIVE:
            k = (s["symbol"], act)
            if k in seen:
                probs.append(f"{n}: дубль открытой сделки {seen[k]}")
            seen[k] = s["id"]
            if not s.get("pair"):
                probs.append(f"{n}: нет источника цены — сделку некому отслеживать")
            vu = s.get("valid_until_ms")
            if st == "pending" and vu and now - vu > 2 * H:
                probs.append(f"{n}: заявка просрочена на {round((now - vu) / H)} ч, но не снята")
            if st == "active" and s.get("exit_by_ms") and now - s["exit_by_ms"] > 2 * H:
                probs.append(f"{n}: срок сделки вышел {round((now - s['exit_by_ms']) / H)} ч назад, но она не закрыта")
            if online and s.get("pair"):
                try:
                    ks = track.klines(s["pair"], "1h", 2)
                    px = ks[-1][4]
                    if now - ks[-1][0] > 3 * H:
                        probs.append(f"{n}: свечи {s['pair']} не обновляются — цена может быть ненастоящей")
                    elif abs(px / (e_px or (lo_e + hi_e) / 2) - 1) > 0.4:
                        probs.append(f"{n}: цена {px} отличается от входа больше чем на 40% — проверь источник {s['pair']}")
                except Exception as ex:
                    probs.append(f"{n}: не удалось получить цену {s['pair']} ({ex})")
    return probs, fixed


def market(data: dict, scr: dict) -> list[str]:
    """Цена в анализе = настоящая цена (CoinGecko ±5%), свечи свежие."""
    probs, now = [], time.time() * 1000
    cg = {m["symbol"].upper(): m.get("current_price") for m in data["markets"]}
    for sym, c in scr["coins"].items():
        px, ref = c.get("price"), cg.get(sym)
        if px and ref and abs(px / ref - 1) > 0.05:
            probs.append(f"{sym}: цена в анализе {px}, а на рынке {ref} — данные неверные")
    for pair, k in (data.get("klines") or {}).items():
        last = (k.get("4h") or [[0]])[-1][0]
        if now - last > 12 * H:
            probs.append(f"{pair}: последние свечи старые ({round((now - last) / H)} ч)")
    return probs


def plan(items: list[dict], coins: dict, cfg: dict) -> list[str]:
    """Каждая сделка в плане внутренне непротиворечива."""
    probs, r = [], cfg["risk"]
    for p in items:
        n = f"{p['symbol']} {p['action']}"
        sign = 1 if p["action"] == "long" else -1
        mid = sum(p["entry"]) / 2
        if sign * (mid - p["stop"]) <= 0 or sign * (p["targets"][0] - mid) <= 0:
            probs.append(f"план {n}: стоп/цель не с той стороны")
        if not p.get("held") and p.get("rr", 0) < r["min_rr"] - 0.05:
            probs.append(f"план {n}: R:R {p.get('rr')} ниже минимума")
        px = (coins.get(p["symbol"]) or {}).get("price")
        if px and abs(mid / px - 1) > 0.25:
            probs.append(f"план {n}: вход {mid:.6g} далеко от цены {px}")
    return probs


def save(probs: list[str], fixed: list[str], where: str):
    OUT.write_text(json.dumps({"ts": int(time.time()), "where": where, "problems": probs, "fixed": fixed},
                              ensure_ascii=False, indent=1))


def run(sig: list[dict], where: str, extra: list[str] | None = None) -> str | None:
    """Проверить журнал (+ доп. проблемы), сохранить, вернуть текст алерта только если набор проблем новый
    (одна и та же проблема не будет приходить каждый час)."""
    probs, fixed = journal(sig)
    probs = (extra or []) + probs
    prev = set(json.loads(OUT.read_text()).get("problems") or []) if OUT.exists() else set()
    save(probs, fixed, where)
    new = [x for x in probs if x not in prev]
    return message(new, fixed)


def message(probs: list[str], fixed: list[str]) -> str | None:
    if not probs and not fixed:
        return None
    from .deliver import e
    m = ["<b>🛠 САМОПРОВЕРКА</b>"]
    if probs:
        m += ["", f"Найдено проблем: {len(probs)} — проверю и исправлю:"] + [f"• {e(x)}" for x in probs[:15]]
    if fixed:
        m += ["", f"Исправлено автоматически: {len(fixed)}"] + [f"• {e(x)}" for x in fixed[:10]]
    return "\n".join(m)


def main():
    """python -m src.audit — проверить журнал; python -m src.audit notify "текст" — отправить алерт."""
    from .main import load_env
    from . import deliver
    load_env()
    if len(sys.argv) > 2 and sys.argv[1] == "notify":
        deliver.send([f"<b>🛠 САМОПРОВЕРКА</b>\n{deliver.e(' '.join(sys.argv[2:]))}"]); return
    sig = track.load()
    probs, fixed = journal(sig)
    track.save(sig)
    print("\n".join(["Проблемы:"] + probs + ["Исправлено:"] + fixed))


if __name__ == "__main__":
    main()
