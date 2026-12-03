"""Сборка данных для сайта: site/data/index.json, r/<id>.json, signals.json, candles/<SYM>.json."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import yaml

from .collect import klines

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "site" / "data"
TZ = ZoneInfo("Europe/Kyiv")
HL = "https://api.hyperliquid.xyz/info"
KEEP_IDEA = ("symbol", "basket", "action", "trade_type", "market", "entry", "stop", "targets", "leverage",
             "horizon", "confidence", "setup", "confluence", "thesis", "fundamentals", "risks", "invalidation")
from .lenses import LENSES
LENS_NAMES = {k: v[0] for k, v in LENSES.items()}
J = dict(ensure_ascii=False, separators=(",", ":"), default=str)


def slim(r: dict) -> dict:
    c = r["council"]
    agents = {}
    for n, v in c["round1"].items():
        r2 = c.get("round2", {}).get(n, {})
        agents[n] = {
            "model": v.get("_model"), "regime": v.get("market_regime"), "btc_bias": v.get("btc_bias"),
            "view": v.get("market_view"),
            "ideas": [{k: i.get(k) for k in KEEP_IDEA} for i in (c["final_ideas"].get(n) or v.get("ideas") or [])],
            "critique": r2.get("critique") or [], "changed_mind": r2.get("changed_mind"),
            "lens": [LENS_NAMES.get(l, l) for l in (c.get("roles") or {}).get(n) or []],
        }
    j = {k: v for k, v in c["judge"].items() if k != "plan"}
    ts = int(datetime.strptime(r["id"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp() * 1000)
    return {"id": r["id"], "ts": ts, "context": r["context"], "table": r.get("table", []),
            "news": r.get("news", [])[:12], "judge": j, "judge_model": c["judge_model"], "min_votes": c["min_votes"],
            "agents": agents, "plan": r["plan"], "rejected": r["rejected"], "stats": r.get("stats") or {},
            "risk_pct": r.get("risk_pct"), "reason": r.get("reason"), "prev_id": r.get("prev_id"), "journal": r.get("journal") or []}


def _candles(sym: str) -> list | None:
    """4h свечи ~80 дней: Binance, иначе Hyperliquid. [t, o, h, l, c]."""
    try:
        ks = klines(f"{sym}USDT", "4h", 480)
        if ks and datetime.now().timestamp() * 1000 - ks[-1][0] < 12 * 3600_000:  # снятая с торгов пара отдаёт старые свечи
            return [k[:5] for k in ks]
    except Exception:
        pass
    try:
        start = int(datetime.now().timestamp() * 1000) - 80 * 86400_000
        rows = httpx.post(HL, json={"type": "candleSnapshot", "req": {"coin": sym, "interval": "4h", "startTime": start}},
                          timeout=20).json()
        return [[x["t"], float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"])] for x in rows] or None
    except Exception:
        return None


def build(limit: int = 60):
    for d in ("r", "candles"):
        (OUT / d).mkdir(parents=True, exist_ok=True)
    files = sorted((ROOT / "data" / "reports").glob("*.json"))[-limit:]
    index, syms = [], {"BTC"}
    for n, f in enumerate(files):
        s = slim(json.loads(f.read_text()))
        (OUT / "r" / f"{f.stem}.json").write_text(json.dumps(s, **J))
        index.append({"id": s["id"], "file": f"r/{f.stem}.json", "regime": s["judge"].get("market_regime"),
                      "trades": len(s["plan"])})
        if n >= len(files) - 5:  # графики для последних отчётов
            syms |= {p["symbol"] for p in s["plan"] + s["rejected"]}
    (OUT / "index.json").write_text(json.dumps(index[::-1], **J))

    full = yaml.safe_load((ROOT / "config.yaml").read_text())
    cfg = full["risk"]
    (OUT / "meta.json").write_text(json.dumps({"deposit": cfg.get("deposit_usd", 1000), "risk_pct": cfg["deposit_risk_pct"],
                                               "start": cfg.get("start_date", ""),
                                               "max_open": (full.get("portfolio") or {}).get("max_open", 5)}, **J))
    sig_f = ROOT / "data" / "signals.json"
    sig = json.loads(sig_f.read_text()) if sig_f.exists() else []
    (OUT / "signals.json").write_text(json.dumps(sig, **J))
    syms |= {s["symbol"] for s in sig}

    with ThreadPoolExecutor(8) as ex:
        for sym, c in zip(syms, ex.map(_candles, syms)):
            if c:
                (OUT / "candles" / f"{sym}.json").write_text(json.dumps(c, **J))
    return index, len(syms)


if __name__ == "__main__":
    i, n = build()
    print(len(i), "reports,", n, "charts")
