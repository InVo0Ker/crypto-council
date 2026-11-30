"""Ежечасный сторож без ИИ: следит за ценой и шлёт короткие алерты в Telegram.
  - сделка из плана: цена в зоне входа / стоп / цель / время входа вышло;
  - монета из «ждём сигнала»: триггер сработал или истёк;
  - резкое движение BTC или сработавший триггер → внеплановый прогон совета (не чаще раза в 4 часа).
Пишет rerun/reason в GITHUB_OUTPUT для workflow.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import deliver, track
from .collect import klines
from .main import load_env, log

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "watch_state.json"
H = 3600_000
BTC_MOVE_PCT = 3.0      # движение BTC от цены отчёта, после которого совет пересобирается
MIN_GAP_H = 4           # не чаще одного внепланового прогона за столько часов
MAX_EXTRA_DAY = 4

e = deliver.e
fp = deliver.fmt_px
ARROW = {"long": "🟢 LONG", "short": "🔴 SHORT"}
EV = {"вход": "▶️ <b>ВХОД ИСПОЛНЕН</b> — цена в зоне входа. Ставь стоп {stop}, цели {tg}.",
      "стоп": "❌ <b>СТОП</b> — сделка закрыта по стопу ({stop}). −1R.",
      "цель 1": "✅ <b>ЦЕЛЬ 1</b> ({t1}) — фиксируй часть, стоп в безубыток.",
      "время вышло": "⌛ <b>ВРЕМЯ ВЫШЛО</b> — вход не случился, идею отменяем. Ордера снять."}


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
    alerts, reasons = [], []

    # 1) сделки из плана: события журнала
    sig = track.load()
    before = {s["id"]: len(s["events"]) for s in sig}
    track.update(sig)
    track.save(sig)
    for s in sig:
        for t, ev in s["events"][before.get(s["id"], 0):]:
            tpl = EV.get(ev)
            if tpl:
                alerts.append(f"<b>{e(s['symbol'])}</b> {ARROW.get(s['action'], '')}\n" + tpl.format(
                    stop=fp(s["stop"]), tg=" / ".join(fp(x) for x in s["targets"]), t1=fp(s["targets"][0])))

    # 2) «ждём сигнала»: триггеры по закрытию часовой свечи
    for w in rep["council"]["judge"].get("watchlist") or []:
        sym, lvl, d = str(w.get("symbol", "")).upper(), w.get("level"), w.get("direction")
        key = f"{rep['id']}|{sym}"
        if not sym or key in st["alerted"] or d not in ("above", "below"):
            continue
        try:
            lvl = float(lvl)
        except (TypeError, ValueError):
            continue
        until = track.kyiv_ms(w.get("valid_until"))
        if until and now > until:
            st["alerted"].append(key)
            alerts.append(f"⌛ <b>{e(sym)}</b>: триггер «{e(deliver._cut(w.get('trigger'), 120))}» не сработал до {e(w.get('valid_until'))} — снимаем с наблюдения.")
            continue
        try:
            ks = [k for k in klines(f"{sym}USDT", "1h", 200, start_ms=rep_ms) if k[0] + H <= now]  # только закрытые свечи
        except Exception:
            continue
        hit = next((k for k in ks if (k[4] >= lvl if d == "above" else k[4] <= lvl)), None)
        if hit:
            st["alerted"].append(key)
            reasons.append(f"сработал триггер {sym}")
            alerts.append(f"🚨 <b>ТРИГГЕР {e(sym)}</b> {ARROW.get(w.get('action'), '')}\n"
                          f"Часовая свеча закрылась {'выше' if d == 'above' else 'ниже'} {fp(lvl)} (close {fp(hit[4])}).\n"
                          f"👉 {e(deliver._cut(w.get('then') or w.get('trigger'), 300))}\n"
                          f"<i>Совет перепроверит сетап внеплановым анализом.</i>")

    # 3) резкое движение BTC
    try:
        btc = klines("BTCUSDT", "1h", 2)[-1][4]
        was = rep["context"]["btc"].get("price")
        if was:
            ch = (btc / was - 1) * 100
            if abs(ch) >= BTC_MOVE_PCT and now - rep_ms >= 2 * H:
                reasons.append(f"BTC {ch:+.1f}% с прошлого отчёта")
    except Exception:
        pass

    st["extra"] = [t for t in st["extra"] if now - t < 24 * H]
    rerun = bool(reasons) and len(st["extra"]) < MAX_EXTRA_DAY and all(now - t >= MIN_GAP_H * H for t in st["extra"]) \
        and now - rep_ms >= 1 * H
    if rerun:
        st["extra"].append(now)
    st["alerted"] = st["alerted"][-300:]
    STATE.write_text(json.dumps(st, ensure_ascii=False))

    if alerts:
        deliver.send(["\n\n".join(["<b>⏰ CRYPTO COUNCIL · сторож</b>"] + alerts)
                      + ("\n\n⚡ Запускаю внеплановый анализ совета…" if rerun else "")])
    log(f"Сторож: алертов {len(alerts)}, причины: {reasons or '—'}, перезапуск: {rerun}")
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"rerun={'true' if rerun else 'false'}\nreason={'; '.join(reasons)}\n")


if __name__ == "__main__":
    main()
