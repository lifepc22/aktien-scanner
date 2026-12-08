#!/usr/bin/env python3
"""Aktien-Scanner: Nasdaq-100-Entdecker.

Prüft täglich alle Nasdaq-100-Werte, die nicht in der Watchlist stehen, mit denselben
Regeln wie die Watchlist (Trend, 52-Wochen-Hoch, Golden Cross) plus Handelsvolumen.
Die interessantesten (bis zu 8) landen in data/discover.json, mit Chartdaten und
– wenn FINNHUB_KEY gesetzt ist – Bewertung. Regelbasiert, keine Anlageberatung, kein KI-Aufruf.
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update import (DATA, LABELS, VOL_HIGH, assess, finnhub_valuation,  # noqa: E402
                    minervini, rs_raw, wyckoff, sma, volume_info, volume_note, write_chart, yahoo_history)

UNIVERSE = os.path.join(DATA, "universe.json")
OUT = os.path.join(DATA, "discover.json")
WATCHLIST = os.path.join(DATA, "watchlist.json")
TOP = 8


def clean_name(n):
    n = re.sub(r"\s+(Class [A-C] )?(Common Stock|Ordinary Shares|American Depositary Shares).*$", "", n or "")
    for _ in range(3):
        n = re.sub(r",? (Inc\.?|Incorporated|Corporation|Corp\.?|Company|Holdings?|plc|N\.V\.|Ltd\.?|Limited)$", "", n).strip()
    return n


def load_universe():
    try:
        out = subprocess.run(["curl", "-s", "-m", "25", "-A", "Mozilla/5.0", "-H", "Accept: application/json",
                              "https://api.nasdaq.com/api/quote/list-type/nasdaq100"],
                             capture_output=True, check=True).stdout
        rows = json.loads(out)["data"]["data"]["rows"]
        uni = [{"tk": x["symbol"], "name": clean_name(x["companyName"])} for x in rows if x.get("symbol")]
        if len(uni) >= 90:
            with open(UNIVERSE, "w", encoding="utf-8") as f:
                json.dump({"updated": datetime.now(timezone.utc).date().isoformat(), "list": uni}, f,
                          ensure_ascii=False, indent=0)
            return uni
    except Exception as e:  # noqa: BLE001
        print(f"  ! Nasdaq-Liste nicht abrufbar ({e}) – nehme gespeicherte Liste")
    with open(UNIVERSE, encoding="utf-8") as f:
        return json.load(f)["list"]


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]
    have = {x["tk"].upper() for x in wl} | {x.get("finnhub", "").upper() for x in wl} | {x.get("yahoo", "").upper() for x in wl}
    try:
        with open(OUT, encoding="utf-8") as f:
            old = {x["tk"]: x for x in json.load(f).get("items", [])}
    except Exception:  # noqa: BLE001
        old = {}
    uni = [u for u in load_universe() if u["tk"].upper() not in have]
    # Doppelklassen (GOOG/GOOGL) nur einmal
    if "GOOGL" in have:
        uni = [u for u in uni if u["tk"] != "GOOG"]
    print(f"Nasdaq 100: {len(uni)} Werte außerhalb der Watchlist")

    try:
        spx_rs = rs_raw([r[1] for r in yahoo_history("^GSPC")[0]])
    except Exception as e:  # noqa: BLE001
        print(f"  ! S&P 500 für relative Stärke: {e}")
        spx_rs = None
    cand = []
    for u in uni:
        tk = u["tk"]
        try:
            vrows, meta = yahoo_history(tk.replace(".", "-"), with_volume=True)
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ {tk}: {e}")
            continue
        rows = [r[:2] for r in vrows][-252:]
        closes = [c for _, c in rows]
        if len(closes) < 210:
            continue
        last, chg = closes[-1], (closes[-1] / closes[-2] - 1) * 100
        s50 = sma(closes, 50)
        act = assess(closes, None)
        vi = volume_info(vrows)
        rvol = vi["rvol"] if vi else 0
        golden = any("Golden Cross" in w for w in act["why"])
        vol_up = rvol >= VOL_HIGH and chg > 0 and s50 and last > s50
        if act["lvl"] == "danger" or not (act["lvl"] == "buy" or vol_up):
            time.sleep(0.15)
            continue
        why = list(act["why"]) if act["lvl"] == "buy" else []
        vn = volume_note(vi, chg)
        if vn:
            why.append(vn)
        if act["trend"] == "auf" and not any("Aufwärtstrend" in w for w in why):
            why.append("Aufwärtstrend: Kurs über SMA 50 und SMA 200")
        score = (3 if act["lvl"] == "buy" else 0) + (2 if golden else 0) + min(rvol, 5) \
            + max(min((act["p20"] or 0) / 10, 2), -1) - (2 if (act["rsi"] or 0) >= 78 else 0)
        cand.append({"tk": tk, "name": u["name"], "price": round(last, 2), "chg": round(chg, 2),
                     "cur": meta.get("currency"), "asOf": rows[-1][0].isoformat(),
                     "lvl": act["lvl"] if act["lvl"] == "buy" else "watch",
                     "label": LABELS["buy"] if act["lvl"] == "buy" else "🔎 Auffällig: hohes Volumen",
                     "why": why, "idea": act["idea"] if act["lvl"] == "buy" else
                     "Beobachten: Hält der Kurs das Niveau, kann ein Trend entstehen",
                     "stop": act["stop"], "rsi": act["rsi"], "p20": act["p20"], "dd": act["dd"], "ev": act["ev"],
                     "vol": vi, "score": round(score, 2), "hi52": round(max(closes), 4), "lo52": round(min(closes), 4),
                     "mm": minervini([r[1] for r in vrows], spx_rs), "wyk": wyckoff([r[1] for r in vrows], [r[2] for r in vrows]),
                     "sma50": round(s50, 4) if s50 else None, "sma200": round(sma(closes, 200), 4) if sma(closes, 200) else None,
                     "hist": [[d.strftime("%d.%m"), round(c, 4)] for d, c in rows[-125:]], "_rows": vrows, "_sym": tk.replace(".", "-")})
        time.sleep(0.15)

    cand.sort(key=lambda x: -x["score"])
    key = os.environ.get("FINNHUB_KEY", "").strip()
    # Bewertung für die besten Kandidaten: teure Werte rutschen nach hinten, faire nach vorn
    for c in cand[:TOP + 8]:
        c["val"] = None
        if key:
            try:
                c["val"] = finnhub_valuation(key, c["tk"])
            except Exception as e:  # noqa: BLE001
                print(f"    ! Bewertung {c['tk']}: {e}")
        lvl = (c["val"] or {}).get("lvl")
        c["score"] = round(c["score"] + {"teuer": -2, "ambitioniert": -0.5, "fair": 1, "guenstig": 1.5}.get(lvl, 0), 2)
        if lvl == "teuer":
            c["why"].append("Achtung: hoch bewertet – Rückschlagrisiko größer")
    cand.sort(key=lambda x: -x["score"])
    top = cand[:TOP]
    today = datetime.now(timezone.utc).date().isoformat()
    os.makedirs(os.path.join(DATA, "charts"), exist_ok=True)
    for c in top:
        try:
            write_chart(c["tk"], c["_sym"], c.pop("_rows"), c["cur"])
        except Exception as e:  # noqa: BLE001
            print(f"    ! Chartdatei {c['tk']}: {e}")
        c.pop("_sym", None)
        c.setdefault("val", None)
        o = old.get(c["tk"])
        c["since"] = o.get("since", today) if o else today
        # neu = gestern noch nicht dabei (Wiederholungslauf am selben Handelstag behält die Markierung)
        c["new"] = o.get("new", False) if o and o.get("asOf") == c["asOf"] else not o
        print(f"  🔎 {c['tk']:6} {c['score']:5.2f}  {c['label']} · " + "; ".join(c["why"]))
    for c in cand[TOP:]:
        c.pop("_rows", None)
        c.pop("_sym", None)

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "universe": len(uni), "hits": len(cand), "items": top,
                   "note": "Regelbasierter Scan der Nasdaq-100-Werte außerhalb der Watchlist, keine Anlageberatung."},
                  f, ensure_ascii=False, indent=1)
    print(f"Fertig: {len(cand)} auffällige Werte, {len(top)} gespeichert, "
          f"{sum(c['new'] for c in top)} neu.")


if __name__ == "__main__":
    main()
