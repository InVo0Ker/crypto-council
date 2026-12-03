"""Ежечасный сторож без ИИ: следит за ценой и шлёт понятный алерт в Telegram — только если что-то произошло.
Разделы алерта: ЗАХОДИМ СЕЙЧАС · МЕНЯЕМ В СДЕЛКАХ · ЗАКРЫТО · НЕ ЗАХОДИМ · В ПЛАНЕ.
Резкое движение BTC или сработавший триггер → внеплановый прогон совета (не чаще раза в 4 часа).
Пишет rerun/reason в GITHUB_OUTPUT для workflow.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from . import deliver, track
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
    now_title = "⏳ ТРИГГЕР СРАБОТАЛ — ПОКА НЕ ВХОДИ" if rerun else "🟢 ЗАХОДИМ СЕЙЧАС"
    now_note = ("   ⏳ <b>Жди отчёт совета (~10 мин).</b> Монета в «✅ Входим» — заходи по уровням отчёта. Нет её там или «отменена» — не заходи."
                if rerun else "   ✅ <b>Входи по этим уровням</b> — условие совета выполнено. Стоп ставь сразу.")
    sec = [("now", now_title), ("change", "✏️ МЕНЯЕМ В СДЕЛКАХ"), ("closed", "🏁 ЗАКРЫТО"),
           ("skip", "⛔ НЕ ЗАХОДИМ"), ("plan", "📋 ВСЕ СДЕЛКИ СЕЙЧАС")]
    for k, title in sec:
        if b.get(k):
            items = [x + ("\n" + now_note if k == "now" else "") for x in b[k]]
            out += ["", f"<b>{title}</b>"] + [f"{i}. {x}" for i, x in enumerate(items, 1)]
    if rerun:
        out += ["", f"⚡ <b>Совет пересобирает план</b> ({e('; '.join(reasons))}). Новый отчёт придёт через ~10 минут."]
    return "\n".join(out)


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
            elif ev == "цель 1":
                b["change"].append(f"{_name(s)} — <b>цель 1 ({fp(s['targets'][0])}) достигнута</b>.\n"
                                   f"   Закрой 30–50% позиции, стоп перенеси в безубыток <b>{fp(s['entry_px'])}</b>."
                                   + (f" Остаток держим до {_tg({'targets': s['targets'][1:]})}." if len(s["targets"]) > 1 else ""))
            elif ev == "стоп":
                b["closed"].append(f"{_name(s)} — <b>закрыта по стопу</b> {fp(s['stop'])} (−1R). Новых действий не нужно.")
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
            reasons.append(f"триггер {sym}")
            b["now"].append(f"<b>{e(sym)}</b> {SIDE.get(w.get('action'), '')} — <b>сработал триггер</b>: часовая свеча закрылась "
                            f"{'выше' if d == 'above' else 'ниже'} {fp(lvl)} (цена {fp(hit[4])}).\n"
                            f"   👉 {e(cut(w.get('then') or w.get('trigger'), 260))}")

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

    news = any(b[k] for k in ("now", "change", "closed", "skip")) or rerun
    if news:
        deliver.send([render(b, rerun, reasons)])
    log(f"Сторож: событий {sum(len(b[k]) for k in ('now', 'change', 'closed', 'skip'))}, причины: {reasons or '—'}, перезапуск: {rerun}")
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"rerun={'true' if rerun else 'false'}\nreason={'; '.join(reasons)}\n")


if __name__ == "__main__":
    main()
