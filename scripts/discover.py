#!/usr/bin/env python3
"""Aktien-Scanner: Radar (Entdecker).

Prüft täglich das breite Feld außerhalb der Watchlist: S&P 500, Nasdaq-100 und DAX 40 (gut 600 Werte).
Nur Technik aus Yahoo-Kursen: Minervini-Trendvorlage, Trendfolge-Signal (Einstieg/Ausstieg), Ausbruchs-Check,
Volumen und Branchen-Geldfluss. Die besten (bis zu 20) landen mit Chartdaten in data/discover.json.
Regelbasiert, keine Anlageberatung, kein KI-Aufruf.
"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update import (DATA, LABELS, VOL_HIGH, assess, finnhub_valuation,  # noqa: E402
                    minervini, rs_raw, trend_signal, wyckoff, sma, volume_info, volume_note, write_chart,
                    yahoo_history)
from score import breakout  # noqa: E402

UNIVERSE = os.path.join(DATA, "universe.json")
OUT = os.path.join(DATA, "discover.json")
WATCHLIST = os.path.join(DATA, "watchlist.json")
SECTORS = os.path.join(DATA, "sectors.json")
TOP = 20
WORKERS = 4

SP500_CSV = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
GICS = {"Information Technology": "XLK", "Health Care": "XLV", "Financials": "XLF", "Consumer Discretionary": "XLY",
        "Communication Services": "XLC", "Industrials": "XLI", "Consumer Staples": "XLP", "Energy": "XLE",
        "Utilities": "XLU", "Real Estate": "XLRE", "Materials": "XLB"}
DAX = {"ADS": "Adidas", "AIR": "Airbus", "ALV": "Allianz", "BAS": "BASF", "BAYN": "Bayer", "BEI": "Beiersdorf",
       "BMW": "BMW", "BNR": "Brenntag", "CBK": "Commerzbank", "CON": "Continental", "DB1": "Deutsche Börse",
       "DBK": "Deutsche Bank", "DHL": "DHL Group", "DTE": "Deutsche Telekom", "DTG": "Daimler Truck",
       "ENR": "Siemens Energy", "EOAN": "E.ON", "FRE": "Fresenius", "G1A": "GEA", "HEI": "Heidelberg Materials",
       "HEN3": "Henkel", "HNR1": "Hannover Rück", "IFX": "Infineon", "MBG": "Mercedes-Benz", "MRK": "Merck KGaA",
       "MTX": "MTU Aero Engines", "MUV2": "Munich Re", "P911": "Porsche", "PAH3": "Porsche SE", "QIA": "Qiagen",
       "RHM": "Rheinmetall", "RWE": "RWE", "SAP": "SAP", "SHL": "Siemens Healthineers", "SIE": "Siemens",
       "SRT3": "Sartorius", "SY1": "Symrise", "VNA": "Vonovia", "VOW3": "Volkswagen", "ZAL": "Zalando"}
DAX_ETF = {"IFX": "SMH", "SAP": "IGV", "RHM": "ITA", "AIR": "ITA", "MTX": "ITA", "ENR": "XLI", "SIE": "XLI",
           "DHL": "XLI", "DTG": "XLI", "G1A": "XLI", "BNR": "XLI", "ALV": "KIE", "MUV2": "KIE", "HNR1": "KIE",
           "CBK": "XLF", "DBK": "XLF", "DB1": "XLF", "DTE": "XLC", "EOAN": "XLU", "RWE": "XLU", "BAS": "XLB",
           "HEI": "XLB", "SY1": "XLB", "BAYN": "XLV", "FRE": "XLV", "MRK": "XLV", "QIA": "XLV", "SHL": "XLV",
           "SRT3": "XLV", "BEI": "XLP", "HEN3": "XLP", "VNA": "XLRE", "ADS": "XLY", "BMW": "XLY", "MBG": "XLY",
           "P911": "XLY", "PAH3": "XLY", "VOW3": "XLY", "CON": "XLY", "ZAL": "XLY"}


def clean_name(n):
    n = re.sub(r"\s+(Class [A-C] )?(Common Stock|Ordinary Shares|American Depositary Shares).*$", "", n or "")
    for _ in range(3):
        n = re.sub(r",? (Inc\.?|Incorporated|Corporation|Corp\.?|Company|Holdings?|plc|N\.V\.|Ltd\.?|Limited)$", "", n).strip()
    return n


def curl(url):
    return subprocess.run(["curl", "-s", "-m", "25", "-A", "Mozilla/5.0", "-H", "Accept: application/json,text/csv",
                           url], capture_output=True, check=True).stdout


def load_universe():
    """S&P 500 + Nasdaq-100 + DAX 40. Fällt eine Quelle aus, wird deren Teil aus der gespeicherten Liste genommen."""
    try:
        with open(UNIVERSE, encoding="utf-8") as f:
            saved = json.load(f).get("list", [])
    except Exception:  # noqa: BLE001
        saved = []
    by = {}

    def add(tk, name, idx, y, etf=None):
        u = by.setdefault(tk, {"tk": tk, "name": name, "idx": [], "y": y})
        if idx not in u["idx"]:
            u["idx"].append(idx)
        if etf and not u.get("etf"):
            u["etf"] = etf

    def from_saved(idx):
        n = 0
        for u in saved:
            if idx in (u.get("idx") or ["NDX"]):
                add(u["tk"], u["name"], idx, u.get("y") or u["tk"].replace(".", "-"), u.get("etf"))
                n += 1
        print(f"  ! {idx}: nehme gespeicherte Liste ({n} Werte)")

    try:
        rows = list(csv.DictReader(io.StringIO(curl(SP500_CSV).decode("utf-8"))))
        if len(rows) < 450:
            raise ValueError(f"nur {len(rows)} Zeilen")
        for r in rows:
            tk = r["Symbol"].strip().upper()
            add(tk, clean_name(r["Security"]), "SPX", tk.replace(".", "-"), GICS.get(r.get("GICS Sector", "")))
    except Exception as e:  # noqa: BLE001
        print(f"  ! S&P-500-Liste nicht abrufbar ({e})")
        from_saved("SPX")
    try:
        rows = json.loads(curl("https://api.nasdaq.com/api/quote/list-type/nasdaq100"))["data"]["data"]["rows"]
        if len(rows) < 90:
            raise ValueError(f"nur {len(rows)} Zeilen")
        for x in rows:
            if x.get("symbol"):
                tk = x["symbol"].strip().upper()
                add(tk, by.get(tk, {}).get("name") or clean_name(x["companyName"]), "NDX", tk.replace(".", "-"))
    except Exception as e:  # noqa: BLE001
        print(f"  ! Nasdaq-100-Liste nicht abrufbar ({e})")
        from_saved("NDX")
    for k, n in DAX.items():
        add(k + ".DE", n, "DAX", k + ".DE", DAX_ETF.get(k))
    uni = sorted(by.values(), key=lambda u: u["tk"])
    with open(UNIVERSE, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).date().isoformat(), "list": uni}, f,
                  ensure_ascii=False, indent=0)
    return uni


IDX_TXT = {"SPX": "S&P 500", "NDX": "Nasdaq 100", "DAX": "DAX"}


def flow_map():
    try:
        with open(SECTORS, encoding="utf-8") as f:
            s = json.load(f)
        return {x["k"]: x for x in s.get("items", [])}, s.get("ind", {}), s.get("secTk", {})
    except Exception:  # noqa: BLE001
        return {}, {}, {}


def scan(u, spx_rs, spx_map):
    """Ein Wert: Kurse holen und alle Technik-Prüfungen rechnen. None = uninteressant oder Fehler."""
    try:
        vrows, meta = yahoo_history(u["y"], with_volume=True)
    except Exception as e:  # noqa: BLE001
        return {"_err": f"{u['tk']}: {e}"}
    rows = [r[:2] for r in vrows][-252:]
    closes = [c for _, c in rows]
    if len(closes) < 210:
        return None
    last, chg = closes[-1], (closes[-1] / closes[-2] - 1) * 100
    act = assess(closes, None)
    if act["lvl"] == "danger":
        return None
    vi = volume_info(vrows)
    mm = minervini([r[1] for r in vrows], spx_rs)
    n = (mm or {}).get("n", 0)
    s50 = sma(closes, 50)
    vol_up = bool(vi and vi["rvol"] >= VOL_HIGH and chg > 0 and s50 and last > s50)
    if not (n >= 6 or act["lvl"] == "buy" or vol_up):
        return None
    lf = trend_signal([r[0].isoformat() for r in vrows], [r[1] for r in vrows], spx_map) if spx_map else None
    hist = [[d.strftime("%d.%m"), round(c, 4)] for d, c in rows[-125:]]
    bo = breakout({"hist": hist, "vol": vi or {}})
    return {"u": u, "vrows": vrows, "rows": rows, "closes": closes, "last": last, "chg": chg, "act": act,
            "vi": vi, "mm": mm, "lf": lf, "bo": bo, "hist": hist, "meta": meta, "vol_up": vol_up}


def days_since(iso):
    try:
        return (datetime.now(timezone.utc).date() - datetime.fromisoformat(iso).date()).days
    except Exception:  # noqa: BLE001
        return 999


def rate(r, flows, today):
    """Radar-Punkte: je höher, desto interessanter. Dazu kurze Schlagworte für die Anzeige."""
    act, mm, lf, bo, vi = r["act"], r["mm"] or {}, r["lf"] or {}, r["bo"] or {}, r["vi"] or {}
    n = mm.get("n", 0)
    pts, tags = n * 4.0, []
    if n >= 7:
        tags.append(["g", f"Minervini {n}/8"])
    if lf.get("st") == "long":
        d = days_since(lf.get("since"))
        if d <= 10:
            pts += 14
            tags.append(["g", "🟢 neues Einstieg-Signal"])
        else:
            pts += 5
            tags.append(["g", f"🟢 Trendfolge seit {d} Tagen"])
    st = bo.get("st")
    if st == "aus":
        pts += 8
        tags.append(["g", "🚀 frischer Ausbruch"])
    elif st == "nah":
        pts += 6 if bo["dist"] <= 3 else 3
        tags.append(["a", f"🎯 {bo['dist']:.1f} % unter der Ausbruchsmarke".replace(".", ",")])
    if st in ("aus", "nah") and bo.get("tight"):
        pts += 2
    if r["vol_up"]:
        pts += 4
        tags.append(["g", f"📊 Volumen {vi['rvol']:.1f}×".replace(".", ",")])
    f = flows.get(r["u"].get("etf") or "")
    if f:
        pts += max(min(f["score"] / 10, 10), -10)
        if f["score"] >= 12:
            tags.append(["g", f"💸 {f['k']} Zufluss"])
        elif f["score"] <= -12:
            tags.append(["r", f"💸 {f['k']} Abfluss"])
    if (act.get("rsi") or 0) >= 78:
        pts -= 3
        tags.append(["r", "überkauft (RSI)"])
    return round(pts, 1), tags


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]
    have = {x["tk"].upper() for x in wl} | {x.get("finnhub", "").upper() for x in wl} \
        | {x.get("yahoo", "").upper() for x in wl}
    have.discard("")
    try:
        with open(OUT, encoding="utf-8") as f:
            old = {x["tk"]: x for x in json.load(f).get("items", [])}
    except Exception:  # noqa: BLE001
        old = {}
    full = load_universe()
    uni = [u for u in full if u["tk"].upper() not in have and u["y"].upper() not in have]
    tks = {u["tk"] for u in uni} | have
    dup = {"GOOG": "GOOGL", "FOX": "FOXA", "NWS": "NWSA"}       # Doppelklassen nur einmal
    uni = [u for u in uni if not (u["tk"] in dup and dup[u["tk"]] in tks)]
    print(f"Radar: {len(full)} Werte im Feld, {len(uni)} außerhalb der Watchlist")

    try:
        spx_rows = yahoo_history("^GSPC")[0]
        spx_rs = rs_raw([r[1] for r in spx_rows])
        spx_map = {r[0].isoformat(): r[1] for r in spx_rows}
    except Exception as e:  # noqa: BLE001
        print(f"  ! S&P 500 für relative Stärke: {e}")
        spx_rs, spx_map = None, {}
    flows, _, _ = flow_map()
    t0 = time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        res = list(ex.map(lambda u: scan(u, spx_rs, spx_map), uni))
    errs = [r["_err"] for r in res if r and "_err" in r]
    res = [r for r in res if r and "_err" not in r]
    print(f"  {len(uni)} geprüft in {time.time() - t0:.0f} s, {len(res)} im Aufwärtstrend/auffällig, {len(errs)} Fehler")
    for e in errs[:15]:
        print("  ✗", e)

    today = datetime.now(timezone.utc).date().isoformat()
    cand = []
    for r in res:
        u, act, vi = r["u"], r["act"], r["vi"]
        pts, tags = rate(r, flows, today)
        why = list(act["why"]) if act["lvl"] == "buy" else []
        vn = volume_note(vi, r["chg"])
        if vn:
            why.append(vn)
        if act["trend"] == "auf" and not any("Aufwärtstrend" in w for w in why):
            why.append("Aufwärtstrend: Kurs über SMA 50 und SMA 200")
        closes = r["closes"]
        s50, s200 = sma(closes, 50), sma(closes, 200)
        cand.append({"tk": u["tk"], "name": clean_name(u["name"]), "idx": u["idx"], "etf": u.get("etf"),
                     "price": round(r["last"], 2), "chg": round(r["chg"], 2),
                     "cur": r["meta"].get("currency"), "asOf": r["rows"][-1][0].isoformat(),
                     "lvl": act["lvl"] if act["lvl"] == "buy" else "watch",
                     "label": LABELS["buy"] if act["lvl"] == "buy" else "📡 Auf dem Radar",
                     "why": why, "idea": act["idea"] if act["lvl"] == "buy" else
                     "Beobachten: Hält der Kurs das Niveau, kann ein Trend entstehen",
                     "stop": act["stop"], "rsi": act["rsi"], "p20": act["p20"], "dd": act["dd"], "ev": act["ev"],
                     "vol": vi, "score": pts, "pts": pts, "tags": tags, "lf": r["lf"], "bo": r["bo"],
                     "hi52": round(max(closes), 4), "lo52": round(min(closes), 4), "mm": r["mm"],
                     "wyk": wyckoff([x[1] for x in r["vrows"]], [x[2] for x in r["vrows"]]),
                     "sma50": round(s50, 4) if s50 else None, "sma200": round(s200, 4) if s200 else None,
                     "hist": r["hist"], "_rows": r["vrows"], "_sym": u["y"]})

    cand.sort(key=lambda x: -x["score"])
    key = os.environ.get("FINNHUB_KEY", "").strip()
    # Bewertung nur für die besten US-Kandidaten: teure Werte rutschen nach hinten, faire nach vorn
    for c in cand[:TOP + 10]:
        c["val"] = None
        if key and not c["tk"].endswith(".DE"):
            try:
                c["val"] = finnhub_valuation(key, c["tk"])
            except Exception as e:  # noqa: BLE001
                print(f"    ! Bewertung {c['tk']}: {e}")
            time.sleep(1.05)
        lvl = (c["val"] or {}).get("lvl")
        c["score"] = c["pts"] = round(c["score"] + {"teuer": -4, "ambitioniert": -1, "fair": 2, "guenstig": 3}.get(lvl, 0), 1)
        if lvl == "teuer":
            c["why"].append("Achtung: hoch bewertet – Rückschlagrisiko größer")
            c["tags"].append(["r", "💰 teuer"])
    cand.sort(key=lambda x: -x["score"])
    top = cand[:TOP]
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
        print(f"  📡 {c['tk']:8} {c['score']:5.1f}  " + " · ".join(t for _, t in c["tags"]))
    for c in cand[TOP:]:
        c.pop("_rows", None)
        c.pop("_sym", None)

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "universe": len(uni), "field": "S&P 500, Nasdaq 100, DAX", "checked": len(uni) - len(errs),
                   "hits": len(cand), "items": top,
                   "note": "Regelbasierter Technik-Scan von S&P 500, Nasdaq 100 und DAX außerhalb der Watchlist, "
                           "keine Anlageberatung."},
                  f, ensure_ascii=False, indent=1)
    print(f"Fertig: {len(cand)} auffällige Werte, {len(top)} gespeichert, {sum(c['new'] for c in top)} neu.")


if __name__ == "__main__":
    main()
