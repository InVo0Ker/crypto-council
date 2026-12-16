"""Совет ИИ-агентов: независимый анализ → взаимная критика → судья."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import lenses, llm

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
            "btc_dominance": round(g.get("btc_dominance") or 0, 1), "btc_filter": (ctx.get("btc_filter") or {}).get("why")}
    rows = ["symbol|price|ch7d|ch30d|rsi_d1|rsi_h4|trend_d1|trend_h4|adx_d1|atr%_h4|support|resistance|fib618|funding8h%|oi_ch%|signals"]
    for s in scr["coins"].values():
        d, h, p, st = s.get("d1") or {}, s.get("h4") or {}, s.get("perp") or {}, s.get("structure") or {}
        z = st.get("zones") or {}
        lv = lambda xs: "/".join(f"{x['level']}x{x['touches']}" for x in xs or [])
        rows.append("|".join(str(x) for x in (s["symbol"], s.get("price"), s.get("ch7d"), s.get("ch30d"),
                    d.get("rsi"), h.get("rsi"), d.get("trend"), h.get("trend"), (st.get("adx_1d") or {}).get("adx"), h.get("atr%"),
                    lv(z.get("support")), lv(z.get("resistance")), (st.get("fib_4h") or {}).get("r0.618"),
                    p.get("funding8h%"), p.get("oi_ch%"), ",".join(st.get("signals") or []))))
    parts = ["## РЫНОК\n" + j(head), "## КАНДИДАТЫ\n" + j(scr["baskets"]),
             "## МОНЕТЫ (support/resistance: уровень x касаний; signals — свежие события структуры)\n" + "\n".join(rows),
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


FAILED: dict[str, str] = {}  # кто из ИИ не ответил в этом прогоне и почему — показываем в отчёте


def _why(errs: list[str]) -> str:
    t = " ".join(errs).lower()
    if "sign in again" in t or "log out" in t or "unauthorized" in t or "401" in t:
        return "истёк вход по подписке — нужно войти заново"
    if "404" in t or "unavailable" in t or "not found" in t:
        return "модель убрали у провайдера — нужна замена"
    if "429" in t or "rate" in t or "quota" in t:
        return "лимит бесплатного тарифа"
    return "ошибка ответа"


LISTS = ("ideas", "revised_ideas", "critique", "watchlist", "avoid", "plan")


def _clean(d) -> dict:
    """ИИ иногда пишет в списке строку вместо объекта — такие элементы выкидываем, чтобы прогон не падал."""
    if not isinstance(d, dict):
        raise ValueError("ответ не JSON-объект")
    for k in LISTS:
        v = d.get(k)
        if v is not None:
            d[k] = [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    return d


def _run(agent: dict, system: str, user: str, log) -> dict | None:
    """Пробует модели по очереди: ошибка API или сломанный JSON → следующая модель."""
    errs = []
    for m in agent["models"]:
        try:
            text, model = llm.complete(agent["provider"], [m], system, user, web=agent.get("web", False))
            data = _clean(llm.parse_json(text))
            data["_model"] = model
            log(f"  ✓ {agent['name']} ({model})")
            return data
        except Exception as e:
            errs.append(f"{m}: {str(e)[:120]}")
    log(f"  ✗ {agent['name']}: {' | '.join(errs)[:300]}")
    FAILED.setdefault(agent["name"], _why(errs))
    return None


def _compact_ideas(ideas: list[dict]) -> list[dict]:
    keys = ("symbol", "basket", "action", "setup", "confluence", "entry", "stop", "targets", "leverage", "confidence", "thesis")
    return [{k: i.get(k) for k in keys} for i in ideas or []]


def run_council(cfg: dict, package: str, log=print, lite: str | None = None) -> dict:
    pk = lambda a: lite if (a.get("lite") and lite) else package  # сжатый пакет для моделей с маленьким лимитом
    agents = active_agents(cfg)
    if not agents:
        raise RuntimeError("Нет доступных агентов: установи claude CLI или добавь API-ключи в .env")
    roles = lenses.assign(agents)
    log("Раунд 1 — независимый анализ: " + ", ".join(f"{a['name']} [{'+'.join(roles[a['name']]) or 'общий'}]" for a in agents))
    sys1 = lambda a: _prompt("analyst", setups=lenses.setups_text(), lens_block=lenses.block(roles[a["name"]]))
    with ThreadPoolExecutor(len(agents)) as ex:
        r1 = dict(zip([a["name"] for a in agents], ex.map(lambda a: _run(a, sys1(a), pk(a), log), agents)))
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
            others = {n: ({"ideas": [{k: i.get(k) for k in ("symbol", "action", "setup", "entry", "stop", "targets", "confidence")}
                                     for i in v.get("ideas") or []]} if small else
                          {"market_view": v.get("market_view"), "ideas": _compact_ideas(v.get("ideas"))})
                      for n, v in r1.items() if n != a["name"]}
            user = (pk(a) + "\n\n## ТВОЙ ОТВЕТ В РАУНДЕ 1\n" + json.dumps(mine, ensure_ascii=False)
                    + "\n\n## ОТВЕТЫ ДРУГИХ АНАЛИТИКОВ\n" + json.dumps(others, ensure_ascii=False))
            return _run({**a, "web": False}, sys2 + "\n\n" + lenses.block(roles[a["name"]]), user, log)
        with ThreadPoolExecutor(len(agents)) as ex:
            r2 = dict(zip([a["name"] for a in agents], ex.map(crit, agents)))
        r2 = {k: v for k, v in r2.items() if v}

    final_ideas = {n: (r2.get(n, {}).get("revised_ideas") or r1[n].get("ideas") or []) for n in r1}
    support = tally(final_ideas, r1, r2, roles)
    min_votes = min(max(cfg["risk"]["min_votes"], len(r1) // 2), len(r1))  # 4 ИИ → 2 голоса, 6 ИИ → 3

    log("Судья — итоговый план")
    council_dump = {
        n: {"market_view": r1[n].get("market_view"), "regime": r1[n].get("market_regime"),
            "btc_bias": r1[n].get("btc_bias"), "final_ideas": final_ideas[n],
            "avoid": r1[n].get("avoid"), "watchlist": r1[n].get("watchlist"),
            "specialization": roles.get(n), "changed_mind": r2.get(n, {}).get("changed_mind")}
        for n in r1}
    votes_view = {k: {"нашли_сами": v["authors"], "за": v["for"], "против": v["against"], "поправить": v["adjust"], "сетапы": v["setups"],
                      "подтверждения": v["confluence"][:8], "аргументы_против": v["objections"][:4]} for k, v in support.items()}
    user = (package + "\n\n## МНЕНИЯ СОВЕТА\n" + json.dumps(council_dump, ensure_ascii=False)
            + "\n\n## ГОЛОСОВАНИЕ СОВЕТА ПО КАЖДОЙ ИДЕЕ (посчитано кодом: автор + согласные в критике)\n"
            + json.dumps(votes_view, ensure_ascii=False))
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
    return {"agents": list(r1), "failed": dict(FAILED), "round1": r1, "round2": r2, "final_ideas": final_ideas,
            "judge": judge, "judge_model": judge_name, "min_votes": min_votes, "support": support, "roles": roles}


def tally(final_ideas: dict, r1: dict, r2: dict, roles: dict) -> dict:
    """Консенсус по каждой идее «МОНЕТА|направление»: кто предложил, кто согласился/против в критике, какие стратегии подтверждают."""
    out = {}
    up = lambda x: str(x or "").upper().strip()

    def slot(sym, act):
        return out.setdefault(f"{sym}|{act}", {"for": [], "authors": [], "against": [], "adjust": [], "setups": [], "confluence": [],
                                              "objections": [], "lenses": []})
    for n, ideas in final_ideas.items():
        for i in ideas or []:
            if i.get("action") not in ("long", "short"):
                continue
            s = slot(up(i.get("symbol")), i["action"])
            if n not in s["for"]:
                s["for"].append(n)
                s["authors"].append(n)
                s["lenses"] += [l for l in roles.get(n) or [] if l not in s["lenses"]]
            if i.get("setup") and i["setup"] not in s["setups"]:
                s["setups"].append(i["setup"])
            conf = i.get("confluence")
            for c in ([conf] if isinstance(conf, str) else conf if isinstance(conf, list) else []):
                if isinstance(c, str) and c not in s["confluence"]:
                    s["confluence"].append(c)
    # авторы идей — чтобы понять направление, если критик его не указал
    authors = {(n, up(i.get("symbol"))): i.get("action") for n, ideas in final_ideas.items() for i in ideas or []}
    for critic, v in r2.items():
        for c in v.get("critique") or []:
            if not isinstance(c, dict):
                continue
            sym = up(c.get("symbol"))
            act = c.get("action") if c.get("action") in ("long", "short") else authors.get((c.get("agent"), sym))
            if act is None:  # критик не указал направление и имя автора не совпало — если по монете одна идея, она и есть
                dirs = [a_ for a_ in ("long", "short") if f"{sym}|{a_}" in out]
                act = dirs[0] if len(dirs) == 1 else None
            key = f"{sym}|{act}"
            if key not in out or critic in out[key]["for"]:
                continue
            s, verdict = out[key], c.get("verdict")
            if verdict in ("agree", "adjust"):
                s["for"].append(critic)
                s["lenses"] += [l for l in roles.get(critic) or [] if l not in s["lenses"]]
                if verdict == "adjust":
                    s["adjust"].append(critic)
                if c.get("comment") and verdict == "agree" and "нейтрал" not in str(c["comment"]).lower():
                    s["confluence"].append(f"{critic}: {str(c['comment'])[:80]}")
            elif verdict == "disagree" and critic not in s["against"]:
                s["against"].append(critic)
                s["objections"].append(f"{critic}: {str(c.get('comment') or '')[:100]}")
    for s in out.values():  # кто и за, и против — считаем по последнему (финальным идеям автора)
        s["against"] = [n for n in s["against"] if n not in s["for"]]
    return out
