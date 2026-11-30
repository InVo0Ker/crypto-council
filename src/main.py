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

from . import collect, council, deliver, quant, risk, track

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


def log(msg: str):
    print(f"[{datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()
    load_env()
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    rid = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    t0 = time.time()

    log("Сбор данных…")
    data = collect.collect_all(cfg)
    log(f"  монет: {len(data['markets'])}, свечи: {len(data['klines'])}, перпы: {len(data['perps'])}, новости: {len(data['news'])}")
    scr = quant.screen(data, cfg)
    ctx = quant.market_context(data, scr)
    log(f"  кандидаты: {json.dumps(scr['baskets'], ensure_ascii=False)}")

    sig = track.load()
    changes = track.update(sig)
    st = track.stats(sig)

    if args.no_llm:
        print(json.dumps({"context": ctx, "baskets": scr["baskets"], "sample": {k: scr["coins"][k] for k in list(scr["coins"])[:3]},
                          "news": data["news"][:5]}, ensure_ascii=False, indent=1))
        log(f"Готово за {time.time() - t0:.0f}с (без ИИ)")
        return

    package = council.build_package(ctx, scr, data["news"], st)
    log(f"Пакет данных для ИИ: {len(package)} символов")
    c = council.run_council(cfg, package, log)
    plan, rejected = risk.apply(c["judge"].get("plan"), c, scr["coins"], cfg)
    log(f"План: {len(plan)} сделок, отсеяно: {len(rejected)}")

    rep = {"id": rid, "context": ctx, "baskets": scr["baskets"], "table": scr["table"], "news": data["news"], "council": c, "plan": plan,
           "rejected": rejected, "changes": changes, "stats": st, "risk_pct": cfg["risk"]["deposit_risk_pct"]}
    msgs = deliver.render(rep)

    if not args.dry_run:
        track.add(sig, plan, data["pairs"], cfg["tracking"]["horizon_days"], rid)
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
