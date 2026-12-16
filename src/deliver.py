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


def setup_name(s) -> str:
    from .lenses import SETUPS
    return SETUPS.get(s, str(s or ""))


def trade_label(p) -> str:
    mk = p.get("market") or ("futures" if p.get("action") == "short" or (p.get("leverage") or 1) > 1 else "spot")
    return f"{TTYPE[trade_type(p)]} · {'фьючерсы' if mk == 'futures' else 'спот'}"


SEP = lambda t: f"<b>━━━ {t} ━━━</b>"
MODE = {"now": "входить сейчас", "limit": "выставить лимитки в зоне входа и ждать", "trigger": "ждать триггер"}
BNAME = {"spot_long": "спот", "swing": "свинг", "futures": "фьючерс", "early_alts": "ранний альт"}


SITE = "https://main-vskrynnyk.github.io/crypto-council/"
SHORT_T = {"scalp": "скальп", "intraday": "интрадей", "swing": "свинг", "position": "позиционная", "spot": "спот"}


def _short(p) -> str:
    mk = p.get("market") or ("futures" if p.get("action") == "short" or (p.get("leverage") or 1) > 1 else "spot")
    return f"{SHORT_T[trade_type(p)]}{' · фьючерсы' if mk == 'futures' else ''}"


def _ico(a) -> str:
    return "🟢" if a == "long" else "🔴"


def render(rep: dict) -> list[str]:
    """Короткий сгруппированный отчёт: что с нашими сделками, новые входы, отмены, ожидание, депозит."""
    c = rep["council"]
    j, ctx = c["judge"], rep["context"]
    fg, btc = ctx.get("fear_greed", {}), ctx.get("btc", {})
    n_ag = len(c["agents"])
    new = [p for p in rep["plan"] if not p.get("held")]
    jr = rep.get("journal") or []
    ours = {(d["symbol"], d["action"]) for d in jr}  # наши открытые сделки и заявки — не «не взяли»
    near = [r for r in rep["rejected"] if len(r.get("votes_checked") or []) >= c["min_votes"] and r.get("entry")
            and (r.get("symbol"), r.get("action")) not in ours
            and "неправильной" not in r["reject"] and "неполные" not in r["reject"]]
    near.sort(key=lambda r: -(float(r.get("confidence") or 0)))

    m = [f"<b>📊 CRYPTO COUNCIL · {_dt(rep['id'])}</b>",
         f"{REGIME.get(j.get('market_regime'), '')} · BTC ${fmt_px(btc.get('price'))} ({btc.get('ch24', 0):+}%) · Страх {fg.get('now', '?')}"]
    fl = c.get("failed") or {}
    if fl:
        m.append(f"⚠️ Не ответили ИИ ({len(c['agents'])} из {len(c['agents']) + len(fl)}): "
                 + "; ".join(f"{e(k)} — {e(v)}" for k, v in fl.items()))
    if rep.get("reason"):
        m.append(f"⚡ Внеплановый: {e(rep['reason'])}")
    m += ["", f"🧭 <b>Коротко:</b> {e(_cut(j.get('headline'), 220))}"]

    bf = ctx.get("btc_filter") or {}
    if bf.get("block"):
        m += ["", f"🛡 <b>Фильтр BTC:</b> {e(bf['why'])}."]
        hit = [d for d in jr if d.get("action") == bf["block"] and d.get("symbol") != "BTC"]
        act = [d for d in hit if d.get("was") == "active"]
        if act:
            m.append(f"⚠️ Открыты против BTC: {e(', '.join(d['symbol'] for d in act))} — стоп не двигать дальше; если BTC продолжит {'падать' if bf['block'] == 'long' else 'расти'}, перевести в безубыток или зафиксировать часть.")

    for f in (rep.get("filters") or {}).values():
        if f.get("changed"):
            m.append(f"{'🔒' if f['on'] else '🔓'} <b>{e(f['name'].capitalize())} {'снова включён' if f['on'] else 'выключен автоматически'}</b>: "
                     f"последние {f['n']} сделок этого типа — средний R {f['avg_R']:+}.")

    if jr:
        WAS = {"pending": "заявка", "active": "в позиции"}
        DEC = {"в силе": "✔️ держим", "изменена": "✏️ меняем", "отменена": "✖️ снять заявку", "закрыть": "🔒 закрыть по рынку"}
        m += ["", "<b>📒 НАШИ СДЕЛКИ</b>"]
        for i, d in enumerate(jr, 1):
            line = f"{i}. <b>{e(d['symbol'])}</b> {_ico(d['action'])} {e(_short(d))} · {WAS.get(d['was'], d['was'])} → <b>{DEC.get(d['decision'], d['decision'])}</b>"
            if d["decision"] == "изменена":
                line += f"\n   {e('; '.join(d['changes']))}"
            elif d["decision"] in ("отменена", "закрыть"):
                line += f"\n   {e(_cut(d['reason'], 140))}"
            m.append(line)

    m += ["", "<b>✅ НОВЫЕ ВХОДЫ</b>" + ("" if new else ": нет")]
    for p in new:
        lev = f" · x{p['leverage']}" if p["leverage"] > 1 else ""
        mode = {"now": "сейчас", "limit": "лимитка", "trigger": "по триггеру"}.get(p.get("entry_mode"), "лимитка")
        m.append(f"• <b>{e(p['symbol'])}</b> {_ico(p['action'])} {e(_short(p))}{lev} · {mode} {fmt_px(min(p['entry']))}–{fmt_px(max(p['entry']))}\n"
                 f"   стоп {fmt_px(p['stop'])} · цели {' / '.join(fmt_px(t) for t in p['targets'][:2])} · R:R {p['rr']}\n"
                 f"   заявка до {_dt(p.get('valid_until'))} · держим ≤ {e(p.get('hold_text'))} · {p.get('confidence')}% · {len(p['votes_checked'])}/{n_ag} ИИ · ⭐ качество {p.get('quality', '—')}"
                 + (f"\n   📐 {e(setup_name(p.get('setup')))}" + (f" ✓ {e(_cut(' · '.join(p['confluence'][:3]), 110))}" if p.get("confluence") else "")
                    if p.get("setup") else ""))

    canc = [x for x in (j.get("previous_review") or []) if x.get("was") != "trade" and x.get("status") == "отменена"]
    if canc:
        m += ["", "<b>✖️ ОТМЕНИЛИ ИДЕИ</b>"] + [f"• {e(x.get('symbol'))} — {e(_cut(x.get('reason'), 110))}" for x in canc[:4]]

    if near:
        m += ["", "<b>⏳ НЕ ВЗЯЛИ</b> (не прошли фильтры)"]
        m += [f"• {e(r['symbol'])} {_ico(r['action'])} качество {r.get('quality', '—')} — {e(_cut(r.get('reject'), 70))}" for r in near[:4]]

    wl = [w for w in (j.get("watchlist") or []) if w.get("level")]
    if wl:
        m += ["", "<b>👀 ЖДЁМ СИГНАЛА</b> (сторож напишет)"]
        m += [f"• {e(w.get('symbol'))} {'выше' if w.get('direction') == 'above' else 'ниже'} {fmt_px(w.get('level'))}"
              f"{' → ' + e(_cut(w.get('then'), 70)) if w.get('then') else ''}" for w in wl[:5]]

    if j.get("avoid"):
        m += ["", "<b>⛔ НЕ ТРОГАЕМ:</b> " + ", ".join(e(a.get("symbol")) for a in j["avoid"][:8])]

    pf = rep.get("portfolio") or {}
    if pf:
        m += ["", f"📦 <b>Портфель:</b> {pf['active']} в позиции + {pf['pending']} заявок · лонгов {pf['longs']}, шортов {pf['shorts']} · риск в работе {pf['active'] + pf['pending']}% депо"]
    dep = rep.get("deposit") or {}
    if dep:
        m += ["", f"💰 <b>Депозит:</b> ${dep['balance']:,.2f} ({dep['pnl']:+,.2f}$) · закрыто {dep['closed']} · риск на сделку ${dep['risk_usd']:,.2f}"]
    fl = [f for f in (rep.get("filters") or {}).values() if f.get("total")]
    if fl:
        m += ["", "🧪 <b>Теневой учёт фильтров</b> (что было бы без них):"]
        for f in fl:
            res = f"закрыто {f['n']}, в плюсе {f['wins']}, средний R {f['avg_R']:+}" if f["n"] else "закрытых пока нет"
            m.append(f"• {e(f['name'])} ({'вкл' if f['on'] else 'выкл'}): отсеял {f['total']}, ведём {f['open']} · {res}")
    m += ["", f'🌐 <a href="{SITE}">Графики, причины и мнения ИИ — на сайте</a>',
          "<i>Аналитика ИИ, не финансовый совет.</i>"]
    return _split("\n".join(m))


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
