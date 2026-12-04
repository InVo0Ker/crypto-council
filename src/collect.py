"""Сбор рыночных данных из бесплатных публичных источников."""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import feedparser
import httpx

CG = "https://api.coingecko.com/api/v3"
BINANCE = "https://data-api.binance.vision/api/v3"   # публичное зеркало спота, без гео-блокировок
HL = "https://api.hyperliquid.xyz/info"              # перпы: funding, open interest

_client = httpx.Client(timeout=30, headers={"User-Agent": "crypto-council/1.0"})


def _get(url: str, params: dict | None = None, headers: dict | None = None, tries: int = 3):
    for i in range(tries):
        try:
            r = _client.get(url, params=params, headers=headers)
            if r.status_code == 429:
                time.sleep(10 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def _cg_headers():
    key = os.getenv("COINGECKO_API_KEY")
    return {"x-cg-demo-api-key": key} if key else None


def coingecko_markets(top_n: int) -> list[dict]:
    out, page = [], 1
    while len(out) < top_n:
        per = min(250, top_n - len(out))
        rows = _get(f"{CG}/coins/markets", {
            "vs_currency": "usd", "order": "market_cap_desc", "per_page": per, "page": page,
            "price_change_percentage": "24h,7d,30d"}, _cg_headers())
        if not rows:
            break
        out += rows
        page += 1
    return out


def coingecko_trending() -> list[dict]:
    try:
        data = _get(f"{CG}/search/trending", headers=_cg_headers())
        return [{"symbol": c["item"]["symbol"].upper(), "name": c["item"]["name"],
                 "rank": c["item"].get("market_cap_rank"), "id": c["item"]["id"]}
                for c in data.get("coins", [])]
    except Exception:
        return []


def coingecko_global() -> dict:
    try:
        d = _get(f"{CG}/global", headers=_cg_headers())["data"]
        return {"total_mcap_usd": d["total_market_cap"]["usd"],
                "mcap_change_24h_pct": d.get("market_cap_change_percentage_24h_usd"),
                "btc_dominance": d["market_cap_percentage"].get("btc"),
                "eth_dominance": d["market_cap_percentage"].get("eth")}
    except Exception:
        return {}


def fear_greed() -> dict:
    try:
        d = _get("https://api.alternative.me/fng/", {"limit": 7})["data"]
        return {"now": int(d[0]["value"]), "label": d[0]["value_classification"],
                "week_ago": int(d[-1]["value"])}
    except Exception:
        return {}


def binance_symbols() -> dict[str, float]:
    """Пара → цена. В списке есть и снятые с торгов пары с замороженной ценой — их отсекаем сверкой с CoinGecko."""
    rows = _get(f"{BINANCE}/ticker/price")
    return {r["symbol"]: float(r["price"]) for r in rows}


IV_MS = {"15m": 900_000, "1h": 3600_000, "4h": 14_400_000, "1d": 86_400_000}


def klines(pair: str, interval: str, limit: int = 220, start_ms: int | None = None) -> list[list]:
    """[open_time, open, high, low, close, volume(USD)] как float. pair "HL:XXX" — свечи перпа Hyperliquid
    (для монет без живой пары на Binance), иначе спот Binance."""
    if pair.startswith("HL:"):
        start = start_ms or int(time.time() * 1000) - limit * IV_MS[interval]
        r = _client.post(HL, json={"type": "candleSnapshot", "req": {"coin": pair[3:], "interval": interval, "startTime": start}})
        r.raise_for_status()
        return [[x["t"], float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]), float(x["v"]) * float(x["c"])]
                for x in r.json()][-limit:]
    params = {"symbol": pair, "interval": interval, "limit": limit}
    if start_ms:
        params["startTime"] = start_ms
    rows = _get(f"{BINANCE}/klines", params)
    return [[r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])] for r in rows]


def klines_sym(sym: str, interval: str, limit: int, start_ms: int | None = None, ref: float | None = None) -> list[list]:
    """Свечи по тикеру: Binance, если пара живая и цена похожа на ref; иначе Hyperliquid."""
    for pair in (f"{sym}USDT", f"HL:{sym}"):
        try:
            ks = klines(pair, interval, limit, start_ms)
        except Exception:
            continue
        if ks and time.time() * 1000 - ks[-1][0] < 3 * IV_MS[interval] and (not ref or abs(ks[-1][4] / ref - 1) < 0.3):
            return ks
    return []


def klines_many(pairs: list[str]) -> dict[str, dict]:
    def one(p):
        try:
            k = {"1d": klines(p, "1d", 220), "4h": klines(p, "4h", 200)}
            if not k["4h"] or time.time() * 1000 - k["4h"][-1][0] > 12 * 3600_000:
                return p, None  # свечи не обновляются — пара снята с торгов
            return p, k
        except Exception:
            return p, None
    with ThreadPoolExecutor(8) as ex:
        return {p: k for p, k in ex.map(one, pairs) if k}


def hyperliquid_perps() -> dict[str, dict]:
    try:
        r = _client.post(HL, json={"type": "metaAndAssetCtxs"})
        r.raise_for_status()
        meta, ctxs = r.json()
        out = {}
        for asset, c in zip(meta["universe"], ctxs):
            name = asset["name"].upper().lstrip("K") if asset["name"].startswith("k") else asset["name"].upper()
            mark = float(c.get("markPx") or 0)
            out[name] = {
                "funding_8h_pct": round(float(c.get("funding") or 0) * 8 * 100, 4),  # HL funding почасовой
                "open_interest_usd": round(float(c.get("openInterest") or 0) * mark),
                "perp_volume_24h_usd": round(float(c.get("dayNtlVlm") or 0)),
                "premium_pct": round(float(c.get("premium") or 0) * 100, 4),
                "max_leverage": asset.get("maxLeverage"),
            }
        return out
    except Exception:
        return {}


def news(feeds: list[str], max_items: int, hours: int = 24) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    items = []
    for url in feeds:
        try:
            resp = _client.get(url, follow_redirects=True)
            f = feedparser.parse(resp.content)
        except Exception:
            continue
        src = url.split("/")[2].replace("www.", "")
        for e in f.entries[:30]:
            t = e.get("published_parsed") or e.get("updated_parsed")
            dt = datetime(*t[:6], tzinfo=timezone.utc) if t else None
            if dt and dt < cutoff:
                continue
            items.append({"src": src, "title": e.get("title", "").strip(),
                          "time": dt.strftime("%m-%d %H:%M") if dt else ""})
    items.sort(key=lambda x: x["time"], reverse=True)
    seen, uniq = set(), []
    for it in items:
        k = it["title"].lower()[:60]
        if k not in seen:
            seen.add(k)
            uniq.append(it)
    return uniq[:max_items]


def defillama_chains() -> list[dict]:
    try:
        rows = _get("https://api.llama.fi/v2/chains")
        rows.sort(key=lambda r: r.get("tvl") or 0, reverse=True)
        return [{"chain": r["name"], "token": r.get("tokenSymbol"), "tvl_bn": round((r.get("tvl") or 0) / 1e9, 2)}
                for r in rows[:15]]
    except Exception:
        return []


def same_asset(exchange_px, cg_px, tol: float = 0.15) -> bool:
    """Пара на бирже — тот же актив и живая: цена близка к CoinGecko (снятые пары замирают, тикеры совпадают у разных монет)."""
    try:
        return bool(exchange_px and cg_px and abs(float(exchange_px) / float(cg_px) - 1) < tol)
    except (TypeError, ValueError, ZeroDivisionError):
        return False


def collect_all(cfg: dict) -> dict:
    u = cfg["universe"]
    excl = set(u["exclude"])
    markets = [m for m in coingecko_markets(u["top_n"]) if m["symbol"].upper() not in excl]
    avail = binance_symbols()
    pairs = {m["symbol"].upper(): m["symbol"].upper() + "USDT" for m in markets
             if same_asset(avail.get(m["symbol"].upper() + "USDT"), m.get("current_price"))}
    try:  # нет на Binance → Hyperliquid, если цена совпадает с CoinGecko (под тем же тикером бывает другой актив)
        mids = _client.post(HL, json={"type": "allMids"}).json()
        for m in markets:
            sym, cp = m["symbol"].upper(), m.get("current_price")
            hp = mids.get(sym)
            if sym not in pairs and same_asset(hp, cp, 0.05):
                pairs[sym] = "HL:" + sym
    except Exception:
        pass
    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "global": coingecko_global(),
        "fear_greed": fear_greed(),
        "markets": markets,
        "trending": coingecko_trending(),
        "klines": klines_many(list(pairs.values())),
        "pairs": pairs,
        "perps": hyperliquid_perps(),
        "chains": defillama_chains(),
        "news": news(cfg["news_feeds"], cfg["news_max"]),
    }
