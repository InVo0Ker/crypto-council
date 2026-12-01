"""Совет ИИ-агентов: независимый анализ → взаимная критика → судья."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import llm

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


def _prompt(name: str, **kw) -> str:
    text = (PROMPTS / f"{name}.md").read_text()
    for k, v in kw.items():
        text = text.replace("{" + k + "}", str(v))
    return text


def build_package(ctx: dict, scr: dict, news: list[dict], track_stats: dict | None, prev: dict | None = None, journal: dict | None = None) -> str:
    j = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    parts = [
        "## РЫНОК\n" + j(ctx),
        "## КАНДИДАТЫ ПО КОРЗИНАМ (отобраны скринером)\n" + j(scr["baskets"]),
        "## ДАННЫЕ ПО МОНЕТАМ\n(цены USD; ch24/ch7d/ch30d — изменение %; d1/h4 — дневной и 4ч таймфрейм; "
        "atr% — средний ход свечи; vol_x — объём к среднему; perp — Hyperliquid funding за 8ч %, OI млн $)\n"
        + "\n".join(j(c) for c in scr["coins"].values()),
        "## НОВОСТИ ЗА 24Ч\n" + "\n".join(f"- [{n['time']} {n['src']}] {n['title']}" for n in news),
    ]
    if journal and (journal["open_and_pending"] or journal["last_closed"]):
        parts.append("## НАШИ СДЕЛКИ (журнал — это реальные позиции и заявки трейдера; по каждой из open_and_pending реши в previous_review: "
                     "в силе / изменена / отменена / закрыть)\n" + j(journal))
    if prev:
        parts.append("## ПРОШЛЫЙ ОТЧЁТ (что совет советовал в прошлый раз — разбери в previous_review)\n" + j(prev))
    if track_stats:
        parts.append("## ТОЧНОСТЬ СОВЕТА ПО ПРОШЛЫМ СИГНАЛАМ\n" + j(track_stats))
    return "\n\n".join(parts)


def build_lite(ctx: dict, scr: dict, news: list[dict], journal: dict | None) -> str:
    """Те же факты, но компактно: одна строка на монету. Для моделей с маленьким лимитом токенов."""
    j = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    b, g = ctx.get("btc") or {}, ctx.get("global") or {}
    head = {"now_kyiv": ctx.get("now_kyiv"), "fear_greed": (ctx.get("fear_greed") or {}).get("now"),
            "btc": {k: b.get(k) for k in ("price", "ch24", "ch7d", "ch30d")}, "btc_d1": b.get("d1"), "btc_h4": b.get("h4"),
            "btc_dominance": round(g.get("btc_dominance") or 0, 1)}
    rows = ["symbol|price|ch24|ch7d|ch30d|rsi_d1|rsi_h4|trend_d1|trend_h4|atr%_h4|lo20_h4|hi20_h4|ema50_d1|funding8h%"]
    for s in scr["coins"].values():
        d, h, p = s.get("d1") or {}, s.get("h4") or {}, s.get("perp") or {}
        rows.append("|".join(str(x) for x in (s["symbol"], s.get("price"), s.get("ch24"), s.get("ch7d"), s.get("ch30d"),
                    d.get("rsi"), h.get("rsi"), d.get("trend"), h.get("trend"), h.get("atr%"), h.get("lo20"), h.get("hi20"),
                    d.get("ema50"), p.get("funding8h%"))))
    parts = ["## РЫНОК\n" + j(head), "## КАНДИДАТЫ\n" + j(scr["baskets"]), "## МОНЕТЫ\n" + "\n".join(rows),
             "## НОВОСТИ\n" + "\n".join(f"- {n['title']}" for n in news[:10])]
    if journal and journal["open_and_pending"]:
        parts.append("## НАШИ СДЕЛКИ\n" + j([{k: x.get(k) for k in ("symbol", "action", "status", "entry", "stop", "targets")}
                                               for x in journal["open_and_pending"]]))
    return "\n\n".join(parts)


def active_agents(cfg: dict) -> list[dict]:
    out, names = [], set()
    for a in cfg["agents"]:
        if a.get("skip_if") in names:
            continue
        if llm.available(a["provider"]):
            out.append(a)
            names.add(a["name"])
    return out


def _run(agent: dict, system: str, user: str, log) -> dict | None:
    """Пробует модели по очереди: ошибка API или сломанный JSON → следующая модель."""
    errs = []
    for m in agent["models"]:
        try:
            text, model = llm.complete(agent["provider"], [m], system, user, web=agent.get("web", False))
            data = llm.parse_json(text)
            data["_model"] = model
            log(f"  ✓ {agent['name']} ({model})")
            return data
        except Exception as e:
            errs.append(f"{m}: {str(e)[:120]}")
    log(f"  ✗ {agent['name']}: {' | '.join(errs)[:300]}")
    return None


def _compact_ideas(ideas: list[dict]) -> list[dict]:
    keys = ("symbol", "basket", "action", "entry", "stop", "targets", "leverage", "confidence", "thesis")
    return [{k: i.get(k) for k in keys} for i in ideas or []]


def run_council(cfg: dict, package: str, log=print, lite: str | None = None) -> dict:
    pk = lambda a: lite if (a.get("lite") and lite) else package  # сжатый пакет для моделей с маленьким лимитом
    agents = active_agents(cfg)
    if not agents:
        raise RuntimeError("Нет доступных агентов: установи claude CLI или добавь API-ключи в .env")
    log(f"Раунд 1 — независимый анализ: {', '.join(a['name'] for a in agents)}")
    sys1 = _prompt("analyst")
    with ThreadPoolExecutor(len(agents)) as ex:
        r1 = dict(zip([a["name"] for a in agents], ex.map(lambda a: _run(a, sys1, pk(a), log), agents)))
    r1 = {k: v for k, v in r1.items() if v}
    if not r1:
        raise RuntimeError("Ни один агент не ответил — проверь авторизацию claude/codex и API-ключи")

    r2 = {}
    if cfg.get("critique_round") and len(r1) >= 2:
        log("Раунд 2 — взаимная критика")
        sys2 = _prompt("critic")

        def crit(a):
            if a["name"] not in r1:
                return None
            mine = {"market_view": r1[a["name"]].get("market_view"), "ideas": _compact_ideas(r1[a["name"]].get("ideas"))}
            small = bool(a.get("lite") and lite)
            others = {n: ({"ideas": [{k: i.get(k) for k in ("symbol", "action", "entry", "stop", "targets", "confidence")}
                                     for i in v.get("ideas") or []]} if small else
                          {"market_view": v.get("market_view"), "ideas": _compact_ideas(v.get("ideas"))})
                      for n, v in r1.items() if n != a["name"]}
            user = (pk(a) + "\n\n## ТВОЙ ОТВЕТ В РАУНДЕ 1\n" + json.dumps(mine, ensure_ascii=False)
                    + "\n\n## ОТВЕТЫ ДРУГИХ АНАЛИТИКОВ\n" + json.dumps(others, ensure_ascii=False))
            return _run({**a, "web": False}, sys2, user, log)
        with ThreadPoolExecutor(len(agents)) as ex:
            r2 = dict(zip([a["name"] for a in agents], ex.map(crit, agents)))
        r2 = {k: v for k, v in r2.items() if v}

    final_ideas = {n: (r2.get(n, {}).get("revised_ideas") or r1[n].get("ideas") or []) for n in r1}
    min_votes = min(max(cfg["risk"]["min_votes"], len(r1) // 2), len(r1))  # 4 ИИ → 2 голоса, 6 ИИ → 3

    log("Судья — итоговый план")
    council_dump = {
        n: {"market_view": r1[n].get("market_view"), "regime": r1[n].get("market_regime"),
            "btc_bias": r1[n].get("btc_bias"), "final_ideas": final_ideas[n],
            "avoid": r1[n].get("avoid"), "watchlist": r1[n].get("watchlist"),
            "critique": r2.get(n, {}).get("critique"), "endorse": r2.get(n, {}).get("endorse"),
            "changed_mind": r2.get(n, {}).get("changed_mind")}
        for n in r1}
    user = package + "\n\n## МНЕНИЯ СОВЕТА\n" + json.dumps(council_dump, ensure_ascii=False)
    sysj = _prompt("judge", min_votes=min_votes, min_rr=cfg["risk"]["min_rr"])
    judge, judge_name = None, None
    for j in cfg["judge"]:
        if not llm.available(j["provider"]):
            continue
        judge = _run({"name": f"Судья/{j['provider']}", **j}, sysj, user, log)
        if judge:
            judge_name = f"{j['provider']}:{judge['_model']}"
            break
    if not judge:
        raise RuntimeError("Судья недоступен")
    return {"agents": list(r1), "round1": r1, "round2": r2, "final_ideas": final_ideas,
            "judge": judge, "judge_model": judge_name, "min_votes": min_votes}
