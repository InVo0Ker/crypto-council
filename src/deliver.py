"""Форматирование отчёта и отправка в Telegram."""
from __future__ import annotations

import html
import os

import httpx

BASKET = {"spot_long": "🏦 Спот (недели–месяцы)", "swing": "🌊 Свинг (дни)",
          "futures": "⚡ Фьючерсы (часы–дни)", "early_alts": "🚀 Ранние альты (высокий риск)"}
REGIME = {"risk_on": "🟢 risk-on", "neutral": "🟡 нейтрально", "risk_off": "🔴 risk-off"}
STATUS = {"tp": "✅ цель 1", "stopped": "❌ стоп", "active": "▶️ вход исполнен", "expired": "⌛ не вошли, время вышло",
          "timeout": "⏱ закрыт по времени"}
e = lambda x: html.escape(str(x if x is not None else ""))


def fmt_px(x) -> str:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return e(x)
    return f"{x:,.0f}" if x >= 1000 else f"{x:.4g}"


def _dt(s) -> str:
    """'2026-12-02 20:00' → '02.12 20:00'."""
    s = str(s or "")
    return e(f"{s[8:10]}.{s[5:7]} {s[11:16]}") if len(s) >= 16 else e(s or "—")


def _cut(t, n: int = 260) -> str:
    t = str(t or "").strip()
    if len(t) <= n:
        return t
    cut = t[:n]
    p = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:p + 1] if p > n * 0.5 else cut.rstrip() + "…")


def _lvl(p) -> str:
    return (f"вход {fmt_px(p['entry'][0])}–{fmt_px(p['entry'][-1])} · стоп {fmt_px(p['stop'])} · "
            f"цели {' / '.join(fmt_px(t) for t in p['targets'][:3])}")


def _arrow(a) -> str:
    return "🟢 лонг" if a == "long" else "🔴 шорт"


TTYPE = {"scalp": "⚡ Скальпинг · минуты–часы", "intraday": "⏱ Интрадей · в течение дня",
         "swing": "🌊 Свинг · 2–10 дней", "position": "🧱 Позиционная · недели", "spot": "🏦 Спот · недели–месяцы"}


def trade_type(p) -> str:
    t = p.get("trade_type")
    if t not in TTYPE:
        t = {"spot_long": "spot", "swing": "swing", "early_alts": "swing", "futures": "intraday"}.get(p.get("basket"), "swing")
    return t


def trade_label(p) -> str:
    mk = p.get("market") or ("futures" if p.get("action") == "short" or (p.get("leverage") or 1) > 1 else "spot")
    return f"{TTYPE[trade_type(p)]} · {'фьючерсы' if mk == 'futures' else 'спот'}"


SEP = lambda t: f"<b>━━━ {t} ━━━</b>"
MODE = {"now": "входить сейчас", "limit": "выставить лимитки в зоне входа и ждать", "trigger": "ждать триггер"}
BNAME = {"spot_long": "спот", "swing": "свинг", "futures": "фьючерс", "early_alts": "ранний альт"}


def render(rep: dict) -> list[str]:
    c = rep["council"]
    j, ctx = c["judge"], rep["context"]
    fg, g = ctx.get("fear_greed", {}), ctx.get("global", {})
    plan, rej = [p for p in rep["plan"] if not p.get("held")], rep["rejected"]  # в «Входим» — только новые сделки
    # «почти прошли»: поддержка совета есть, не хватило только уверенности/R:R
    near = [r for r in rej if len(r.get("votes_checked") or []) >= c["min_votes"] and r.get("entry")
            and "неправильной" not in r["reject"] and "неполные" not in r["reject"]]
    near.sort(key=lambda r: -(float(r.get("confidence") or 0)))

    m1 = [f"<b>📊 CRYPTO COUNCIL · {e(rep['id'])}</b>",
          f"{REGIME.get(j.get('market_regime'), '')} · Страх/жадность {fg.get('now', '?')} · "
          f"BTC ${fmt_px(ctx['btc'].get('price'))} ({ctx['btc'].get('ch24'):+}%) · BTC.D {g.get('btc_dominance', 0):.1f}%",
          *([f"⚡ <b>Внеплановый анализ:</b> {e(rep['reason'])}"] if rep.get("reason") else []),
          "", SEP("🧭 ИТОГ"), f"<b>{e(_cut(j.get('headline'), 300))}</b>", ""]
    jr = rep.get("journal") or []
    if jr:
        WAS = {"pending": "заявка", "active": "позиция"}
        m1 += [SEP("📒 НАШИ СДЕЛКИ — что с ними делать")]
        for i, d in enumerate(jr, 1):
            head = f"{i}. <b>{e(d['symbol'])}</b> {_arrow(d['action'])} · {e(trade_label(d))} · {WAS.get(d['was'], d['was'])}"
            if d["decision"] == "отменена":
                m1.append(f"{head}\n   ✖️ <b>Отменяем — сними ордер.</b> {e(_cut(d['reason'], 220))}")
            elif d["decision"] == "закрыть":
                m1.append(f"{head}\n   🔒 <b>Закрой по рынку</b> ~{fmt_px(d.get('exit_px'))} ({d.get('r', 0):+}R). {e(_cut(d['reason'], 220))}")
            elif d["decision"] == "изменена":
                m1.append(f"{head}\n   ✏️ <b>Меняем:</b> {e('; '.join(d['changes']))}. Переставь ордер/стоп. {e(_cut(d['reason'], 160))}")
            else:
                m1.append(f"{head}\n   ✔️ <b>Держим как есть.</b> {e(_cut(d['reason'], 200))}")
        m1.append("")
    pr = [x for x in (j.get("previous_review") or []) if x.get("was") != "trade"]
    if pr:
        ICON = {"в силе": "✔️", "изменена": "✏️", "отменена": "✖️", "сработала": "🎯"}
        m1 += [SEP(f"🔄 ЧТО ИЗМЕНИЛОСЬ С {rep.get('prev_id') or 'ПРОШЛОГО ОТЧЁТА'}")]
        m1 += [f"{ICON.get(x.get('status'), '•')} <b>{e(x.get('symbol'))}</b> — {e(x.get('status'))}: {e(_cut(x.get('reason'), 160))}" for x in pr[:8]]
        m1.append("")
    if plan:
        m1.append("<b>✅ Входим:</b>")
        m1 += [f"• <b>{e(p['symbol'])}</b> {_arrow(p['action'])} · {e(trade_label(p))} · "
               f"{e(p.get('confidence'))}% · {len(p['votes_checked'])}/{len(c['agents'])} ИИ"
               + (f"\n  ⏰ {e(_cut(p.get('when'), 200))}" if p.get("when") else "")
               + f"\n  🕑 ордер ждём до <b>{_dt(p.get('valid_until'))}</b> · после входа держим максимум <b>{e(p.get('hold_text'))}</b>" for p in plan]
    else:
        m1.append("<b>✅ Входим:</b> сегодня нет — ни одна идея не прошла консенсус и риск-фильтр. Ждём.")
    if near:
        m1 += ["", "<b>⏳ Почти готовы</b> (совет за, но мало уверенности — только малым размером или ждать):"]
        m1 += [f"• <b>{e(r['symbol'])}</b> {_arrow(r['action'])} · {e(trade_label(r))}\n  {r.get('confidence')}% · {len(r['votes_checked'])}/{len(c['agents'])} ИИ · "
               f"{_lvl(r)}" for r in near[:4]]
    if j.get("watchlist"):
        m1 += ["", "<b>👀 Ждём сигнала:</b>"]
        m1 += [f"• <b>{e(w.get('symbol'))}</b> {_arrow(w.get('action')) if w.get('action') else ''} — {e(_cut(w.get('trigger'), 160))}"
               + (f" · <i>до {e(w.get('valid_until'))}</i>" if w.get("valid_until") else "")
               + (f"\n  👉 {e(_cut(w.get('then'), 200))}" if w.get("then") else "") for w in j["watchlist"][:6]]
        m1.append("<i>Сторож проверяет триггеры каждый час и напишет, когда сработает.</i>")
    if j.get("avoid"):
        m1 += ["", "<b>⛔ Не трогать:</b> " + ", ".join(e(a.get("symbol")) for a in j["avoid"])]
        m1 += [f"• {e(a.get('symbol'))} — {e(_cut(a.get('reason'), 120))}" for a in j["avoid"][:6]]

    for p in plan:
        lev = f" · плечо x{p['leverage']}" if p["leverage"] > 1 else ""
        m1 += ["", SEP(f"🎯 {p['symbol']} {_arrow(p['action']).upper()}"),
               f"🏷 <b>Тип: {e(trade_label(p))}</b>",
               f"⏰ <b>Когда:</b> {e(_cut(p.get('when'), 250)) or MODE.get(p.get('entry_mode'), '—')}"
               ,
               f"🕑 <b>Сроки:</b> заявку держим до <b>{_dt(p.get('valid_until'))}</b> — не исполнилась, снимаем. "
               f"После входа держим максимум <b>{e(p.get('hold_text'))}</b> — не дошло до цели, закрываем по рынку.",
               f"📍 {_lvl(p)}",
               f"📐 R:R {p['rr']} · стоп −{p['stop_pct']}%{lev} · размер ~{p['position_pct_of_deposit']}% депо (риск {rep['risk_pct']}%)",
               f"🗳 {p.get('confidence')}% · за: {e(', '.join(p['votes_checked']))}",
               f"💡 <b>Почему:</b> {e(_cut(p.get('why'), 350))}",
               f"🏗 <b>Проект:</b> {e(_cut(p.get('fundamentals'), 250))}",
               f"🧭 <b>Как входить:</b> {e(_cut(p.get('how_to_enter'), 350))}",
               f"⚠️ <b>Риски:</b> {e(_cut(p.get('risks'), 200))}",
               f"🚫 <b>Отмена:</b> {e(_cut(p.get('invalidation'), 150))}"]
    for r in near[:2]:  # подробности по лучшим «почти готовым»
        m1 += ["", SEP(f"⏳ {r['symbol']} {_arrow(r['action']).upper()} — наблюдаем"),
               f"<b>{e(trade_label(r))}</b> · срок {e(r.get('horizon'))}",
               f"📍 {_lvl(r)} · R:R {r.get('rr')}",
               f"❗ Не прошла фильтр: {e(r['reject'])}",
               f"💡 {e(_cut(r.get('why'), 280))}",
               f"🧭 {e(_cut(r.get('how_to_enter'), 280))}"]

    # Голосование совета (по итоговым идеям после критики)
    votes = {}
    for n, ideas in c["final_ideas"].items():
        for i in ideas or []:
            k = (str(i.get("symbol", "")).upper(), i.get("action"))
            votes.setdefault(k, []).append(n)
    m2 = [SEP("🗳 ГОЛОСОВАНИЕ ИИ")]
    for n, v in c["round1"].items():
        picks = " ".join(f"{i.get('symbol')}{'↑' if i.get('action') == 'long' else '↓'}" for i in c["final_ideas"].get(n, []))
        m2.append(f"• <b>{e(n)}</b> · {REGIME.get(v.get('market_regime'), '?')} · BTC {e(v.get('btc_bias'))} · идеи: {e(picks) or '—'}")
    top = sorted(votes.items(), key=lambda kv: -len(kv[1]))[:8]
    if top:
        m2.append("Консенсус: " + " · ".join(f"<b>{e(s)}</b>{'↑' if a == 'long' else '↓'} {len(ns)}/{len(c['agents'])}" for (s, a), ns in top))
    m2.append(f"Судья: {e(c['judge_model'])}")
    m2 += ["", SEP("📈 РЫНОК"), e(_cut(j.get("market_summary"), 700)), "", f"<b>BTC:</b> {e(_cut(j.get('btc_outlook'), 400))}"]
    if j.get("disagreements"):
        m2 += ["", SEP("⚔️ ГДЕ ИИ НЕ СОГЛАСНЫ")] + [f"• {e(_cut(d, 220))}" for d in j["disagreements"][:4]]
    if rep["changes"] or rep.get("stats"):
        m2 += ["", SEP("📒 ЖУРНАЛ СИГНАЛОВ")]
        m2 += [f"• {e(s['symbol'])} {_arrow(s['action'])}: {STATUS.get(s['status'], s['status'])}"
               + (f" {s['r']:+}R" if s.get("r") is not None else "") for s in rep["changes"]]
        st = rep.get("stats")
        if st:
            m2.append(f"За {st['days']}д: {st['all']['n']} сделок · винрейт {st['all']['winrate%']}% · средний {st['all']['avg_R']}R")
            m2 += [f"  {e(k)}: {v['winrate%']}% / {v['avg_R']}R ({v['n']})" for k, v in st["by_agent"].items()]
    m2 += ["", f"🛡 {e(_cut(j.get('risk_note'), 400))}", "<i>Аналитика ИИ, не финансовый совет. Решения и риски — твои.</i>"]
    return _split("\n".join(m1)) + _split("\n".join(m2))


def _split(text: str, n: int = 3900) -> list[str]:
    parts, cur = [], ""
    for block in text.split("\n\n"):
        if len(cur) + len(block) + 2 > n and cur:
            parts.append(cur)
            cur = ""
        while len(block) > n:
            parts.append(block[:n]); block = block[n:]
        cur += ("\n\n" if cur else "") + block
    return parts + ([cur] if cur else [])


def send(messages: list[str]):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("Нет TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID")
    for m in messages:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30,
                       json={"chat_id": chat, "text": m, "parse_mode": "HTML", "disable_web_page_preview": True})
        if r.status_code != 200:  # если HTML сломался — шлём текстом
            httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30,
                       json={"chat_id": chat, "text": html.unescape(m.replace("<b>", "").replace("</b>", "")
                                                                  .replace("<i>", "").replace("</i>", ""))})
