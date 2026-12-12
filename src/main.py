"""Crypto Council — точка входа.
  python -m src.main             полный прогон + отправка в Telegram
  python -m src.main --dry-run   полный прогон, отчёт в консоль
  python -m src.main --no-llm    только данные и скринер (проверка без ИИ)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from . import audit, collect, council, deliver, portfolio, quant, risk, shadow, track

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Kyiv")


def load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


PK = ("symbol", "action", "trade_type", "entry", "stop", "targets", "confidence", "when", "valid_until")


def oi_change(data: dict) -> None:
    """Изменение open interest с прошлого запуска совета (растёт OI + цена = новые деньги в тренде)."""
    p = ROOT / "data" / "oi_prev.json"
    try:
        old = json.loads(p.read_text())
    except (OSError, ValueError):
        old = {}
    now = time.time()
    hrs = round((now - old.get("_ts", now)) / 3600, 1)
    for sym, x in data["perps"].items():
        o = (old.get(sym) or {}).get("oi")
        if o and hrs >= 1:
            x["oi_change_pct"] = round((x["open_interest_usd"] / o - 1) * 100, 1)
            x["oi_change_hours"] = hrs
    snap = {sym: {"oi": x["open_interest_usd"]} for sym, x in data["perps"].items() if x.get("open_interest_usd")}
    snap["_ts"] = now
    p.write_text(json.dumps(snap, separators=(",", ":")))


def prev_summary(sig: list[dict]) -> dict | None:
    """Сжатый прошлый отчёт — память совета между прогонами."""
    files = sorted((ROOT / "data" / "reports").glob("*.json"))
    if not files:
        return None
    r = json.loads(files[-1].read_text())
    j, mv = r["council"]["judge"], r["council"]["min_votes"]
    return {"id": r["id"], "btc_price_then": r["context"]["btc"].get("price"),
            "plan": [{k: p.get(k) for k in PK} for p in r["plan"]],
            "near": [{**{k: p.get(k) for k in PK}, "reject": p.get("reject")} for p in r["rejected"]
                     if len(p.get("votes_checked") or []) >= mv],
            "watchlist": j.get("watchlist") or [],
            "open_signals": [{k: s.get(k) for k in ("symbol", "action", "status", "entry", "stop", "targets")}
                             for s in sig if s["status"] in ("pending", "active")]}


def journal_summary(sig: list[dict]) -> dict:
    """Наши сделки — что совет обязан помнить: открытые, заявки и последние итоги."""
    keep = ("symbol", "action", "trade_type", "status", "entry", "entry_px", "stop", "targets", "last_px", "r", "when")
    act = [{**{k: s.get(k) for k in keep}, "since": s.get("report_id")} for s in sig if s["status"] in ("pending", "active")]
    done = [{k: s.get(k) for k in keep} for s in sorted(sig, key=lambda x: x.get("closed_ms") or 0)[-10:]
            if s["status"] not in ("pending", "active")]
    return {"open_and_pending": act, "last_closed": done}


def log(msg: str):
    print(f"[{datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def btc_shadow(c: dict, ctx: dict, scr: dict, cfg: dict, off: set, n_ag: int, regime) -> list[dict]:
    """Фильтр BTC отсекает идеи ещё у судьи (он знает правило), поэтому в тень ничего не попадало.
    Берём идеи самих аналитиков в запрещённую сторону и прогоняем через те же проверки: что отсеял
    только фильтр BTC — ведём на бумаге. В отчёт и план они не попадают."""
    bf = ctx.get("btc_filter") or {}
    if not bf.get("block"):
        return []
    planned = {(str(p.get("symbol", "")).upper(), p.get("action")) for p in c["judge"].get("plan") or []}
    ideas = {}
    for lst in (c.get("final_ideas") or {}).values():
        for i in lst or []:
            if not isinstance(i, dict):
                continue
            k = (str(i.get("symbol", "")).upper(), i.get("action"))
            if k[1] == bf["block"] and k[0] != "BTC" and k not in planned:
                ideas.setdefault(k, {**i, "symbol": k[0]})
    if not ideas:
        return []
    _, rej = risk.apply(list(ideas.values()), c, scr["coins"], cfg, set(), off)
    risk.timing(rej, cfg)
    out = []
    for x in rej:
        if x.get("shadow") and "btc" in (x.get("filtered_by") or []):
            x["quality"] = portfolio.quality(x, scr["coins"].get(x["symbol"]), n_ag, regime)
            out.append(x)
    log(f"  тень фильтра BTC: идей аналитиков {len(ideas)}, прошли остальные проверки {len(out)}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--skip-if-fresh", type=float, default=0, help="пропустить, если последний отчёт моложе N часов")
    args = ap.parse_args()
    if args.skip_if_fresh:
        last = sorted((ROOT / "data" / "reports").glob("*.json"))
        made = last and datetime.strptime(last[-1].stem, "%Y-%m-%d_%H%M").replace(tzinfo=TZ).timestamp()  # время из имени файла
        if made and time.time() - made < args.skip_if_fresh * 3600:
            log(f"Свежий отчёт {last[-1].name} уже есть — плановый прогон пропущен"); return
    load_env()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    rid = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    t0 = time.time()

    log("Сбор данных…")
    sig = track.load()
    prev = prev_summary(sig)
    if prev:  # монеты из прошлого плана всегда попадают в данные
        extra = {x["symbol"] for k in ("plan", "near", "watchlist", "open_signals") for x in prev[k] if x.get("symbol")}
        extra |= {s["symbol"] for s in sig if s["status"] in ("pending", "active")}
        cfg["universe"]["always_include"] = sorted(set(cfg["universe"]["always_include"]) | extra)
    data = collect.collect_all(cfg)
    log(f"  монет: {len(data['markets'])}, свечи: {len(data['klines'])}, перпы: {len(data['perps'])}, новости: {len(data['news'])}")
    oi_change(data)
    scr = quant.screen(data, cfg)
    ctx = quant.market_context(data, scr)
    ctx["now_kyiv"] = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    sh = shadow.load()
    track.update(sh)
    filters = shadow.evaluate(sig, sh, cfg)
    off = {k for k, v in filters.items() if not v["on"]}
    ctx["btc_filter"] = risk.btc_filter(scr["coins"], "btc" in off)
    ctx["filters"] = {k: ("выключен" if k in off else "включён") for k in filters}
    log(f"  кандидаты: {json.dumps(scr['baskets'], ensure_ascii=False)}")

    changes = track.update(sig)
    st = track.stats(sig)
    portfolio.SETUP_STATS.update({k: {"n": v["n"], "avg_r": v["avg_R"]} for k, v in (st.get("by_setup") or {}).items()})

    if args.no_llm:
        print(json.dumps({"context": ctx, "baskets": scr["baskets"], "sample": {k: scr["coins"][k] for k in list(scr["coins"])[:3]},
                          "news": data["news"][:5]}, ensure_ascii=False, indent=1))
        log(f"Готово за {time.time() - t0:.0f}с (без ИИ)")
        return

    package = council.build_package(ctx, scr, data["news"], st, prev, journal_summary(sig))
    log(f"Пакет данных для ИИ: {len(package)} символов")
    lite = council.build_lite(ctx, scr, data["news"], journal_summary(sig))
    c = council.run_council(cfg, package, log, lite)
    c["judge"]["watchlist"] = risk.filter_watchlist(c["judge"].get("watchlist"), scr["coins"], log)
    held = {(s["symbol"], s["action"]) for s in sig if s["status"] in ("pending", "active")}
    plan, rejected = risk.apply(c["judge"].get("plan"), c, scr["coins"], cfg, held, off)
    risk.timing(plan + rejected, cfg)
    regime, n_ag = c["judge"].get("market_regime"), len(c["round1"])
    plan, rej_more, cancels = portfolio.select(plan, sig, scr["coins"], n_ag, regime, cfg)
    for x in rejected:
        x["quality"] = portfolio.quality(x, scr["coins"].get(x["symbol"]), n_ag, regime)
    rejected = rej_more + rejected
    log(f"Отбор по качеству: в плане {len(plan)}, снимаем заявок {len(cancels)}, отсеяно {len(rej_more)}")
    review = [{**x, "was": "trade", "status": "отменена"} for x in cancels] + (c["judge"].get("previous_review") or [])
    prices = {k: v.get("price") for k, v in scr["coins"].items()}
    journal = track.reconcile(sig, plan, review, prices)
    new_plan = [p for p in plan if (p["symbol"], p["action"]) not in held]
    log(f"План: {len(plan)} сделок, отсеяно: {len(rejected)}")

    rep = {"id": rid, "context": ctx, "baskets": scr["baskets"], "table": scr["table"], "news": data["news"], "council": c, "plan": plan,
           "rejected": rejected, "changes": changes, "stats": st, "risk_pct": cfg["risk"]["deposit_risk_pct"],
           "reason": os.getenv("RERUN_REASON") or None, "prev_id": prev and prev["id"], "journal": journal,
           "portfolio": None, "filters": filters,
           "deposit": track.balance(sig, cfg["risk"].get("deposit_usd", 1000), cfg["risk"]["deposit_risk_pct"])}

    if not args.dry_run:
        track.add(sig, new_plan, data["pairs"], cfg["tracking"]["horizon_days"], rid)
        n_sh = shadow.add(sh, rejected + btc_shadow(c, ctx, scr, cfg, off, n_ag, regime), data["pairs"], cfg, rid)
        shadow.save(sh)
        shadow.save_state(filters)
        log(f"Теневой учёт: +{n_sh} сделок, отсеянных фильтрами")
    try:  # самопроверка: данные, план и журнал не противоречат друг другу
        am = audit.run(sig, rep["id"], audit.market(data, scr) + audit.plan(plan, scr["coins"], cfg))
    except Exception as ex:
        am = f"<b>🛠 САМОПРОВЕРКА</b>\nсама проверка упала: {deliver.e(str(ex))}"
    rep["portfolio"] = portfolio.summary(sig, cfg)
    msgs = deliver.render(rep) + ([am] if am else [])
    track.save(sig)
    out = ROOT / "data" / "reports" / f"{rid.replace(' ', '_').replace(':', '')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str))

    if args.dry_run:
        print("\n\n".join(msgs))
    else:
        deliver.send(msgs)
        log("Отправлено в Telegram")
    log(f"Готово за {time.time() - t0:.0f}с · отчёт {out.relative_to(ROOT)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as ex:
        log(f"ОШИБКА: {ex}")
        try:
            load_env()
            deliver.send([f"⚠️ Crypto Council: прогон упал\n{ex}"[:3900]])
        except Exception:
            pass
        sys.exit(1)
