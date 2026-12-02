"""Структура рынка — объективные признаки для разных стратегий (считает код, ИИ только интерпретируют).

Свеча: [open_time, open, high, low, close, volume]. Признаки по 4h (основной ТФ) и 1d (старшие уровни):
  smc       — структура HH/HL/LH/LL, слом структуры (BOS / CHoCH), выносы ликвидности, равные хаи/лои, FVG, ордерблок
  levels    — зоны поддержки/сопротивления с числом касаний, профиль объёма (POC, VAH, VAL)
  fib       — последний крупный импульс, уровни коррекции 0.382–0.786 и цели 1.272/1.618 (без волн Эллиотта)
  breakout  — сжатие волатильности, диапазон, пробой с объёмом, ретест
  trend     — ADX (сила тренда), сила монеты относительно BTC
"""
from __future__ import annotations


def _p(x):
    if x is None:
        return None
    return float(f"{x:.4g}") if abs(x) < 1000 else round(x, 1)


def _atr(k, n=14):
    tr = [max(k[i][2] - k[i][3], abs(k[i][2] - k[i - 1][4]), abs(k[i][3] - k[i - 1][4])) for i in range(1, len(k))]
    xs = tr[-n:]
    return sum(xs) / len(xs) if xs else 0


def pivots(k, n=3):
    """Фрактальные экстремумы: [(idx, 'H'|'L', price)] в порядке времени."""
    out = []
    for i in range(n, len(k) - n):
        h, l = k[i][2], k[i][3]
        if all(h >= k[j][2] for j in range(i - n, i + n + 1)) and any(h > k[j][2] for j in range(i - n, i + n + 1) if j != i):
            out.append((i, "H", h))
        if all(l <= k[j][3] for j in range(i - n, i + n + 1)) and any(l < k[j][3] for j in range(i - n, i + n + 1) if j != i):
            out.append((i, "L", l))
    return out


def smc(k, piv, atr, px=None):
    px, n = px or k[-1][4], len(k)
    hs = [p for p in piv if p[1] == "H"][-4:]
    ls = [p for p in piv if p[1] == "L"][-4:]
    out = {}
    # структура по последним двум хаям и лоям
    if len(hs) >= 2 and len(ls) >= 2:
        hh, hl = hs[-1][2] > hs[-2][2], ls[-1][2] > ls[-2][2]
        out["structure"] = ("bullish (HH+HL)" if hh and hl else "bearish (LH+LL)" if not hh and not hl
                            else "mixed (HH+LL)" if hh else "mixed (LH+HL)")
        trend = "bull" if hh and hl else "bear" if not hh and not hl else None
        # слом структуры: закрытие за последним свинг-хаем / лоем
        lh, ll = hs[-1], ls[-1]
        up_i = next((i for i in range(lh[0] + 1, n) if k[i][4] > lh[2]), None)
        dn_i = next((i for i in range(ll[0] + 1, n) if k[i][4] < ll[2]), None)
        if up_i is not None and (dn_i is None or up_i > dn_i):
            out["break"] = {"type": "BOS up" if trend == "bull" else "CHoCH up", "level": _p(lh[2]), "bars_ago": n - 1 - up_i}
        elif dn_i is not None:
            out["break"] = {"type": "BOS down" if trend == "bear" else "CHoCH down", "level": _p(ll[2]), "bars_ago": n - 1 - dn_i}
    # вынос ликвидности за последние 3 свечи: тень за свинг-экстремумом, закрытие обратно
    for i in range(n - 3, n):
        hi, lo, c = k[i][2], k[i][3], k[i][4]
        prev_l = [p for p in piv if p[1] == "L" and i - 40 <= p[0] < i - 1]
        prev_h = [p for p in piv if p[1] == "H" and i - 40 <= p[0] < i - 1]
        ml = min(prev_l, key=lambda p: p[2]) if prev_l else None
        mh = max(prev_h, key=lambda p: p[2]) if prev_h else None
        if ml and lo < ml[2] and c > ml[2]:
            out["sweep"] = {"side": "sell-side swept (лои сняты, закрытие выше)", "level": _p(ml[2]), "bars_ago": n - 1 - i}
        if mh and hi > mh[2] and c < mh[2]:
            out["sweep"] = {"side": "buy-side swept (хаи сняты, закрытие ниже)", "level": _p(mh[2]), "bars_ago": n - 1 - i}
    # равные хаи/лои = скопление стопов (магнит для цены)
    tol = 0.25 * atr

    def eq(side):
        ps = [p[2] for p in piv[-30:] if p[1] == side]
        best = None
        for a in ps:
            cl = [b for b in ps if abs(b - a) <= tol]
            m = sum(cl) / len(cl)
            if len(cl) >= 2 and ((side == "H" and min(cl) > px) or (side == "L" and max(cl) < px)):  # весь кластер с нужной стороны
                d = abs(m - px)
                if best is None or d < best[0]:
                    best = (d, m, len(cl))
        return {"level": _p(best[1]), "touches": best[2]} if best else None
    out["equal_highs_above"], out["equal_lows_below"] = eq("H"), eq("L")
    # незакрытые FVG (разрыв между свечой i-2 и i) за последние 40 свечей — ближайшие сверху и снизу
    up, dn = None, None
    for i in range(max(2, n - 40), n):
        a, c = k[i - 2], k[i]
        if c[3] > a[2]:  # бычий разрыв
            lo, hi = a[2], c[3]
            if all(k[j][3] > lo for j in range(i + 1, n)) and hi < px:
                dn = (lo, hi) if dn is None or hi > dn[1] else dn
        if c[2] < a[3]:  # медвежий разрыв
            lo, hi = c[2], a[3]
            if all(k[j][2] < hi for j in range(i + 1, n)) and lo > px:
                up = (lo, hi) if up is None or lo < up[0] else up
    out["fvg_above"] = [_p(up[0]), _p(up[1])] if up else None
    out["fvg_below"] = [_p(dn[0]), _p(dn[1])] if dn else None
    # ордерблок: последняя противоположная свеча перед сломом структуры
    br = out.get("break")
    if br:
        i_br = n - 1 - br["bars_ago"]
        bull = "up" in br["type"]
        for i in range(i_br - 1, max(0, i_br - 15), -1):
            o, c = k[i][1], k[i][4]
            if (bull and c < o) or (not bull and c > o):
                out["order_block"] = {"side": "bullish" if bull else "bearish", "zone": [_p(k[i][3]), _p(k[i][2])]}
                break
    return {k_: v for k_, v in out.items() if v}


def zones(k4, k1, piv4, piv1, atr4, px=None):
    """Зоны S/R: кластеры экстремумов 4h+1d ширина ±0.5 ATR(4h), сила = касания."""
    px = px or k4[-1][4]
    lv = sorted([(p[2], 1) for p in piv4[-40:]] + [(p[2], 2) for p in piv1[-30:]])  # дневной экстремум весит вдвое
    cl, w = [], 0.5 * atr4
    for x, wt in lv:
        if cl and x - sum(v for v, _ in cl[-1]) / len(cl[-1]) <= w:  # сравниваем с центром зоны, а не цепочкой
            cl[-1].append((x, wt))
        else:
            cl.append([(x, wt)])
    # зона = минимум 2 касания или один дневной экстремум + касание; touches — реальное число касаний
    zs = [(sum(v for v, _ in c) / len(c), len(c)) for c in cl if sum(wt for _, wt in c) >= 3 or len(c) >= 2]
    sup = sorted([z for z in zs if z[0] < px], key=lambda z: -z[0])[:2]
    res = sorted([z for z in zs if z[0] > px], key=lambda z: z[0])[:2]
    f = lambda z: {"level": _p(z[0]), "touches": z[1], "dist%": round((z[0] / px - 1) * 100, 1)}
    return {"support": [f(z) for z in sup], "resistance": [f(z) for z in res]}


def volume_profile(k, bars=120, bins=40):
    k = k[-bars:]
    lo, hi = min(r[3] for r in k), max(r[2] for r in k)
    if hi <= lo:
        return None
    step = (hi - lo) / bins
    vol = [0.0] * bins
    for r in k:
        a, b = int((r[3] - lo) / step), int((r[2] - lo) / step)
        a, b = max(0, min(bins - 1, a)), max(0, min(bins - 1, b))
        for j in range(a, b + 1):
            vol[j] += r[5] / (b - a + 1)
    poc = max(range(bins), key=lambda j: vol[j])
    tot, acc, a, b = sum(vol), vol[poc], poc, poc
    while acc < 0.7 * tot and (a > 0 or b < bins - 1):
        na = vol[a - 1] if a > 0 else -1
        nb = vol[b + 1] if b < bins - 1 else -1
        if nb >= na:
            b += 1; acc += vol[b]
        else:
            a -= 1; acc += vol[a]
    mid = lambda j: lo + (j + 0.5) * step
    return {"poc": _p(mid(poc)), "vah": _p(lo + (b + 1) * step), "val": _p(lo + a * step)}


def fib(k, piv, atr, px=None):
    """Последний крупный импульс (ход ≥ 4 ATR между экстремумами) и уровни Фибоначчи от него."""
    px = px or k[-1][4]
    for i in range(len(piv) - 1, 0, -1):
        b = piv[i]
        for j in range(i - 1, max(-1, i - 8), -1):
            a = piv[j]
            if a[1] != b[1] and abs(b[2] - a[2]) >= 4 * atr:
                up = b[1] == "H"
                rng = b[2] - a[2]
                # экстремум после b не должен перекрыть импульс
                ext = max(r[2] for r in k[b[0]:]) if up else min(r[3] for r in k[b[0]:])
                if (up and ext > b[2]) or (not up and ext < b[2]):
                    b = (b[0], b[1], ext); rng = ext - a[2]
                lvl = lambda f_: _p(b[2] - rng * f_)
                return {"impulse": "up" if up else "down", "from": _p(a[2]), "to": _p(b[2]),
                        "retrace_now": round((b[2] - px) / rng, 2),
                        "r0.382": lvl(0.382), "r0.5": lvl(0.5), "r0.618": lvl(0.618), "r0.786": lvl(0.786),
                        "ext1.272": lvl(-0.272), "ext1.618": lvl(-0.618)}
    return None


def breakout(k, atr, px=None):
    c = [r[4] for r in k]
    n = len(k)

    def bbw(i):
        xs = c[i - 19:i + 1]
        m = sum(xs) / 20
        sd = (sum((x - m) ** 2 for x in xs) / 20) ** 0.5
        return 4 * sd / m if m else 0
    if n < 140:
        return None
    w = [bbw(i) for i in range(n - 120, n)]
    pct = round(100 * sum(x < w[-1] for x in w) / len(w))
    rh, rl = max(r[2] for r in k[-21:-1]), min(r[3] for r in k[-21:-1])
    va = sum(r[5] for r in k[-21:-1]) / 20
    vx = round(k[-1][5] / va, 2) if va else 1  # k — уже только закрытые свечи
    out = {"squeeze": pct <= 20, "bb_width_pctile": pct, "range20": [_p(rl), _p(rh)], "range_width%": round((rh / rl - 1) * 100, 1)}
    for i in range(n - 6, n):  # пробой за последние 6 свечей
        if k[i][4] > max(r[2] for r in k[i - 20:i]):
            out["break"] = {"dir": "up", "level": _p(max(r[2] for r in k[i - 20:i])), "bars_ago": n - 1 - i}
        elif k[i][4] < min(r[3] for r in k[i - 20:i]):
            out["break"] = {"dir": "down", "level": _p(min(r[3] for r in k[i - 20:i])), "bars_ago": n - 1 - i}
    b = out.get("break")
    if b:
        lv, after = b["level"], k[n - 1 - b["bars_ago"]:]
        out["break"]["retest"] = any(abs((r[3] if b["dir"] == "up" else r[2]) - lv) <= 0.3 * atr for r in after[1:])
        live = px or c[-1]
        out["break"]["holding"] = (live > lv) if b["dir"] == "up" else (live < lv)
    out["vol_x_last_closed"] = vx
    return out


def adx(k, n=14):
    if len(k) < 3 * n:
        return None
    pdm, mdm, tr = [], [], []
    for i in range(1, len(k)):
        up, dn = k[i][2] - k[i - 1][2], k[i - 1][3] - k[i][3]
        pdm.append(up if up > dn and up > 0 else 0)
        mdm.append(dn if dn > up and dn > 0 else 0)
        tr.append(max(k[i][2] - k[i][3], abs(k[i][2] - k[i - 1][4]), abs(k[i][3] - k[i - 1][4])))

    def wilder(xs):
        s = sum(xs[:n]); out = [s]
        for x in xs[n:]:
            s = s - s / n + x; out.append(s)
        return out
    a, p, m = wilder(tr), wilder(pdm), wilder(mdm)
    dx = []
    for t, pp, mm in zip(a, p, m):
        pdi, mdi = 100 * pp / t if t else 0, 100 * mm / t if t else 0
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0)
    v = sum(dx[:n]) / n
    for x in dx[n:]:
        v = (v * (n - 1) + x) / n
    return {"adx": round(v, 1), "dir": "+DI" if p[-1] > m[-1] else "-DI"}


def analyze(kl: dict, btc: dict | None = None, snap: dict | None = None) -> dict | None:
    # только ЗАКРЫТЫЕ свечи: текущая ещё формируется, и её «слом» или «вынос» может исчезнуть к закрытию
    k4, k1 = (kl.get("4h") or [])[:-1], (kl.get("1d") or [])[:-1]
    if len(k4) < 60 or len(k1) < 30:
        return None
    px = kl["4h"][-1][4]  # живая цена: «выше/ниже цены» и расстояния считаем от неё
    a4, a1 = _atr(k4), _atr(k1)
    p4, p1 = pivots(k4, 3), pivots(k1, 3)
    out = {
        "smc_4h": smc(k4, p4, a4, px),
        "smc_1d": {k_: v for k_, v in smc(k1, p1, a1, px).items() if k_ in ("structure", "break", "sweep")},
        "zones": zones(k4, k1, p4, p1, a4, px),
        "vprofile_4h": volume_profile(k4),
        "fib_4h": fib(k4, p4, a4, px),
        "breakout_4h": breakout(k4, a4, px),
        "adx_4h": adx(k4), "adx_1d": adx(k1),
    }
    if btc and snap and snap.get("symbol") != "BTC":
        out["rs_vs_btc"] = {"7d": round((snap.get("ch7d") or 0) - (btc.get("ch7d") or 0), 1),
                            "30d": round((snap.get("ch30d") or 0) - (btc.get("ch30d") or 0), 1)}
    return {k_: v for k_, v in out.items() if v}


def signals(st: dict) -> list[str]:
    """Короткие метки свежих событий — для скринера и для глаз ИИ."""
    s4 = st.get("smc_4h") or {}
    tags = []
    if (b := s4.get("break")) and b["bars_ago"] <= 6:
        tags.append(b["type"])
    if s4.get("sweep"):
        tags.append("sweep " + ("low" if "sell" in s4["sweep"]["side"] else "high"))
    bo = st.get("breakout_4h") or {}
    if bo.get("squeeze"):
        tags.append("squeeze")
    if (b := bo.get("break")) and b.get("holding"):
        tags.append(f"breakout {b['dir']}" + (" +retest" if b.get("retest") else ""))
    f = st.get("fib_4h") or {}
    if f and 0.5 <= (f.get("retrace_now") or 0) <= 0.79:
        tags.append(f"fib golden zone ({f['impulse']} impulse)")
    z = st.get("zones") or {}
    for side in ("support", "resistance"):
        for x in z.get(side) or []:
            if abs(x["dist%"]) <= 2 and x["touches"] >= 3:
                tags.append(f"at {side} ({x['touches']} touches)")
                break
    return tags
