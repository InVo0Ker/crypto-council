"""Ежечасный сторож без ИИ: следит за ценой и шлёт понятный алерт в Telegram — только если что-то произошло.
Разделы алерта: ЗАХОДИМ СЕЙЧАС · МЕНЯЕМ В СДЕЛКАХ · ЗАКРЫТО · НЕ ЗАХОДИМ · В ПЛАНЕ.
Резкое движение BTC или сработавший триггер → внеплановый прогон совета (не чаще раза в 4 часа).
Пишет rerun/reason в GITHUB_OUTPUT для workflow.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import audit, deliver, track
from .collect import klines, klines_sym
from .main import TZ, load_env, log

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "watch_state.json"
H = 3600_000
BTC_MOVE_PCT = 3.0      # движение BTC от цены отчёта, после которого совет пересобирается
MIN_GAP_H = 4           # не чаще одного внепланового прогона за столько часов
MAX_EXTRA_DAY = 4

e, fp, cut = deliver.e, deliver.fmt_px, deliver._cut
SIDE = {"long": "LONG 🟢", "short": "SHORT 🔴"}


def _t(ms) -> str:
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%d.%m %H:%M") if ms else "—"


def _name(s) -> str:
    """Монета, направление и тип сделки — всегда видно, что это за сделка."""
    return f"<b>{e(s['symbol'])}</b> {SIDE.get(s.get('action'), '')} · {e(deliver.trade_label(s))}"


def _zone(s) -> str:
    return f"{fp(min(s['entry']))}–{fp(max(s['entry']))}"


def _tg(s) -> str:
    return " → ".join(fp(x) for x in s["targets"])


def render(b: dict, rerun: bool, reasons: list[str]) -> str:
    """b: now / change / closed / skip / plan — списки готовых строк."""
    out = [f"<b>⏰ СТОРОЖ · {datetime.now(TZ):%d.%m %H:%M}</b>"]
    # Сработал триггер: если совет перепроверяет — пока не входим, иначе входим по плану. Одно чёткое действие.
    # Триггер уже проверен кодом (R:R от текущей цены, стоп, фильтр BTC) и записан в журнал — действие одно: входить.
    now_title = "🟢 ЗАХОДИМ СЕЙЧАС"
    now_note = "   ✅ <b>Входи по этим уровням</b> — условие выполнено и проверено. Стоп ставь сразу."
    sec = [("now", now_title), ("change", "✏️ МЕНЯЕМ В СДЕЛКАХ"), ("closed", "🏁 ЗАКРЫТО"),
           ("skip", "⛔ НЕ ЗАХОДИМ"), ("plan", "📋 ВСЕ СДЕЛКИ СЕЙЧАС")]
    for k, title in sec:
        if b.get(k):
            items = [x + ("\n" + now_note if k == "now" else "") for x in b[k]]
            out += ["", f"<b>{title}</b>"] + [f"{i}. {x}" for i, x in enumerate(items, 1)]
    if rerun:
        out += ["", f"⚡ <b>Совет пересобирает план</b> ({e('; '.join(reasons))}). Новый отчёт придёт через ~10 минут."]
    return "\n".join(out)


def _num(t: str) -> float | None:
    t = t.strip().rstrip(".,")
    t = t.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t) else t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _levels(w: dict) -> tuple[float | None, list[float]]:
    """Стоп и цели триггера: из полей stop/targets, иначе из текста «then» («стоп 0.082, цели 0.09/0.093»)."""
    try:
        stop = float(w["stop"])
    except (KeyError, TypeError, ValueError):
        m = re.search(r"стоп\s*([\d.,]+)", str(w.get("then") or ""))
        stop = _num(m.group(1)) if m else None
    tg = []
    for x in w.get("targets") or []:
        try:
            tg.append(float(x))
        except (TypeError, ValueError):
            pass
    if not tg:
        m = re.search(r"цел[иья]?\s*([\d.,/ →–-]+)", str(w.get("then") or ""))
        tg = [v for v in (_num(x) for x in re.split(r"[/ →–-]+", m.group(1)) if x.strip(" ,")) if v] if m else []
    return stop, tg


def check_trigger(w: dict, sym: str, px: float, rep: dict, cfg: dict) -> tuple[dict | None, str]:
    """Проверка сработавшего триггера по фактической цене: те же правила, что для сделок совета.
    Возвращает (сделка для журнала | None, причина отказа)."""
    from . import risk
    act = w.get("action")
    stop, tg = _levels(w)
    if act not in ("long", "short") or not stop or not tg:
        return None, "у триггера нет стопа или целей"
    sign = 1 if act == "long" else -1
    tg = [t for t in tg if sign * (t - px) > 0]
    if sign * (px - stop) <= 0:
        return None, f"цена {fp(px)} уже за стопом {fp(stop)}"
    if not tg:
        return None, f"цена {fp(px)} уже прошла все цели — поздно"
    r, rr = cfg["risk"], abs(tg[0] - px) / abs(px - stop)
    if rr < r["min_rr"] - 0.05:
        return None, f"от текущей цены {fp(px)} прибыль/риск {rr:.1f} < {r['min_rr']} (стоп {fp(stop)}, цель {fp(tg[0])}) — поезд ушёл"
    stop_pct = abs(px - stop) / px * 100
    row = next((t for t in rep.get("table") or [] if t.get("symbol") == sym), {})
    atr4 = (row.get("h4") or {}).get("atr%")
    k = risk.min_stop_atr({"trade_type": "swing"}, r)
    off = {k_ for k_, v in (rep.get("filters") or {}).items() if not v.get("on", True)}
    if atr4 and stop_pct < k * atr4 - 0.05 and "stop_atr" not in off:
        return None, f"стоп {stop_pct:.1f}% в шуме (меньше {k}×ATR 4h = {k * atr4:.1f}%)"
    bf = (rep.get("context") or {}).get("btc_filter") or {}
    if bf.get("block") == act and sym != "BTC":
        return None, bf.get("why") or "фильтр BTC"
    if stop_pct > r["max_stop_pct"].get("swing", 12) + 0.1:
        return None, f"стоп {stop_pct:.1f}% слишком широкий"
    return {"stop": stop, "targets": tg, "rr": round(rr, 2), "stop_pct": round(stop_pct, 2)}, ""


def _state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {"alerted": [], "extra": []}


def main():
    load_env()
    now = int(time.time() * 1000)
    st = _state()
    files = sorted((ROOT / "data" / "reports").glob("*.json"))
    if not files:
        log("Нет отчётов"); return
    rep = json.loads(files[-1].read_text())
    rep_ms = track.kyiv_ms(rep["id"]) or now
    import yaml
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    b = {"now": [], "change": [], "closed": [], "skip": [], "plan": []}
    reasons = []

    # 1) сделки из плана: что произошло за час
    sig = track.load()
    before = {s["id"]: len(s["events"]) for s in sig}
    track.update(sig)
    track.save(sig)
    for s in sig:
        for t, ev in s["events"][before.get(s["id"], 0):]:
            if ev == "вход":
                b["change"].append(f"{_name(s)} — <b>вход исполнен</b> ~{fp(s['entry_px'])}.\n"
                                   f"   Сразу поставь стоп <b>{fp(s['stop'])}</b>. Цели: {_tg(s)}.\n"
                                   f"   ⏳ Держим максимум до <b>{_t(s.get('exit_by_ms'))}</b> ({e(s.get('hold_text') or '')}) — не дошло до цели, закрываем по рынку.")
            elif ev.startswith("безубыток"):
                b["change"].append(f"{_name(s)} — прошла +1R в нашу сторону. <b>Перенеси стоп в безубыток: {fp(s['stop'])}</b> (точка входа).\n"
                                   f"   Теперь сделка без риска. Цели прежние: {_tg(s)}.")
            elif ev == "цель 1":
                b["closed"].append(f"{_name(s)} — <b>цель 1 ({fp(s['targets'][0])}) достигнута, {s.get('r', 0):+}R</b>.\n"
                                   f"   <b>Закрой позицию полностью</b> — сделка закрыта и записана в журнал по цели 1.")
            elif ev == "стоп":
                b["closed"].append(f"{_name(s)} — <b>закрыта по {'безубытку' if abs(s.get('r', -1)) < 0.05 else 'стопу'}</b> {fp(s['stop'])} ({s.get('r', -1):+}R). Новых действий не нужно.")
            elif ev == "время вышло":
                b["closed"].append(f"{_name(s)} — <b>вход не случился</b> до {_t(s.get('valid_until_ms'))}. <b>Сними лимитные ордера.</b>")
            elif ev == "время сделки вышло":
                b["closed"].append(f"{_name(s)} — <b>время сделки вышло</b> ({e(s.get('hold_text') or '')}), цель не достигнута. "
                                   f"<b>Закрой позицию по рынку</b> (~{fp(s.get('last_px'))}, {s.get('r', 0):+}R).")

    # 1б) напоминания: заявка/сделка истекает в ближайшие 3 часа
    for s in sig:
        for st_key, ms, txt in (("pending", s.get("valid_until_ms"), "заявка истекает"), ("active", s.get("exit_by_ms"), "время сделки истекает")):
            key = f"remind|{s['id']}|{st_key}"
            if s["status"] == st_key and ms and 0 < ms - now <= 3 * H and key not in st["alerted"]:
                st["alerted"].append(key)
                b["change"].append(f"{_name(s)} — ⏳ <b>{txt} в {_t(ms)}</b>. "
                                   + ("Не исполнится до этого — сними ордер." if st_key == "pending" else "Не дойдёт до цели — закрой по рынку."))

    # 2) «ждём сигнала»: триггеры по закрытию часовой свечи
    for w in rep["council"]["judge"].get("watchlist") or []:
        sym, d = str(w.get("symbol", "")).upper(), w.get("direction")
        key = f"{rep['id']}|{sym}"
        if not sym or key in st["alerted"] or d not in ("above", "below"):
            continue
        try:
            lvl = float(w.get("level"))
        except (TypeError, ValueError):
            continue
        until = track.kyiv_ms(w.get("valid_until"))
        if until and now > until:
            st["alerted"].append(key)
            b["skip"].append(f"<b>{e(sym)}</b> — условие «{e(cut(w.get('trigger'), 90))}» не выполнилось до {_t(until)}. Не заходим, снято с наблюдения.")
            continue
        try:
            ks = [k for k in klines_sym(sym, "1h", 200, start_ms=rep_ms, ref=lvl) if k[0] + H <= now]  # только закрытые свечи
        except Exception:
            continue
        hit = next((k for k in ks if (k[4] >= lvl if d == "above" else k[4] <= lvl)), None)
        if hit:
            st["alerted"].append(key)
            px = ks[-1][4]  # проверяем по последней закрытой свече, а не по свече срабатывания
            act = w.get("action")
            ok, why = check_trigger(w, sym, px, rep, cfg)
            cond = f"часовая свеча закрылась {'выше' if d == 'above' else 'ниже'} {fp(lvl)}"
            if not ok:
                b["skip"].append(f"<b>{e(sym)}</b> {SIDE.get(act, '')} — триггер сработал ({cond}), но <b>не заходим</b>: {e(why)}.")
                continue
            if any(s["symbol"] == sym and s["action"] == act and s["status"] in ("pending", "active") for s in sig):
                continue
            hold = (cfg.get("timing") or {}).get("max_hold_h", {}).get("swing", 240)
            t_in = ks[-1][0] + H
            sig.append({"id": f"{rep['id']}-{sym}-{act}-trg", "report_id": rep["id"], "created_ms": t_in, "checked_ms": t_in,
                        "symbol": sym, "pair": track.pair_of(sym, px), "basket": "futures" if act == "short" else "swing",
                        "action": act, "entry": [px, px], "stop": ok["stop"], "targets": ok["targets"], "rr": ok["rr"],
                        "confidence": None, "votes": [], "expires_ms": t_in + hold * H, "valid_until_ms": None,
                        "when": f"Триггер: {w.get('trigger') or cond}", "entry_mode": "trigger", "trade_type": "swing",
                        "setup": w.get("setup"), "hold_h": hold, "hold_text": f"{round(hold / 24)} дн", "source": "trigger",
                        "status": "active", "entry_px": px, "entry_ms": t_in, "stop0": ok["stop"], "exit_by_ms": t_in + hold * H,
                        "events": [[t_in, "вход"]]})
            track.save(sig)
            b["now"].append(f"<b>{e(sym)}</b> {SIDE.get(act, '')} — <b>сработал триггер</b>: {cond}. Цена сейчас <b>{fp(px)}</b>.\n"
                            f"   Вход ~{fp(px)} · стоп <b>{fp(ok['stop'])}</b> ({ok['stop_pct']}%) · цели {_tg(ok)} · R:R {ok['rr']}\n"
                            f"   Записано в журнал и на сайт.")

    # 3) сводка: что запланировано и что открыто (только если есть что сообщить)
    for s in sig:
        if s["status"] == "active":
            b["plan"].append(f"{_name(s)}\n   <b>в позиции</b> от ~{fp(s['entry_px'])} · стоп {fp(s['stop'])} · цели {_tg(s)} · держим до {_t(s.get('exit_by_ms'))}")
        elif s["status"] == "pending":
            b["plan"].append(f"{_name(s)}\n   <b>лимитка</b> {_zone(s)} · стоп {fp(s['stop'])} · ордер снять в {_t(s.get('valid_until_ms') or s['expires_ms'])}")

    # 4) резкое движение BTC
    try:
        btc, was = klines("BTCUSDT", "1h", 2)[-1][4], rep["context"]["btc"].get("price")
        if was and abs(btc / was - 1) * 100 >= BTC_MOVE_PCT and now - rep_ms >= 2 * H:
            reasons.append(f"BTC {(btc / was - 1) * 100:+.1f}% с прошлого отчёта")
    except Exception:
        pass

    st["extra"] = [t for t in st["extra"] if now - t < 24 * H]
    rerun = bool(reasons) and len(st["extra"]) < MAX_EXTRA_DAY and now - rep_ms >= H \
        and all(now - t >= MIN_GAP_H * H for t in st["extra"])
    if rerun:
        st["extra"].append(now)
    st["alerted"] = st["alerted"][-300:]
    STATE.write_text(json.dumps(st, ensure_ascii=False))

    try:
        am = audit.run(sig, "watch")
        track.save(sig)  # самопроверка могла исправить учёт
    except Exception as ex:
        am = f"<b>🛠 САМОПРОВЕРКА</b>\nсама проверка упала: {e(str(ex))}"
    news = any(b[k] for k in ("now", "change", "closed", "skip")) or rerun
    if news:
        deliver.send([render(b, rerun, reasons)])
    if am:
        deliver.send([am])
    log(f"Сторож: событий {sum(len(b[k]) for k in ('now', 'change', 'closed', 'skip'))}, причины: {reasons or '—'}, перезапуск: {rerun}")
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"rerun={'true' if rerun else 'false'}\nreason={'; '.join(reasons)}\n")


if __name__ == "__main__":
    main()
