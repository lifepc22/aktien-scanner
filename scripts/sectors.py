#!/usr/bin/env python3
"""Aktien-Scanner: Branchen-Geldfluss – wohin fließt das Geld gerade?

Nachbau ohne Bezahldaten: 11 US-Sektor-ETFs (SPDR) und gut 15 Branchen-ETFs werden mit dem
S&P 500 (SPY) verglichen. Je ETF zählen vier Dinge (alle aus Yahoo-Tageskursen mit Hoch/Tief/Volumen):

  rel. Stärke 1 Monat 30 %   Kurs des ETF geteilt durch SPY, Veränderung über 21 Handelstage
  rel. Stärke 3 Monate 25 %  dasselbe über 63 Handelstage (der längere Trend)
  rel. Stärke 1 Woche 15 %   dasselbe über 5 Handelstage (frische Drehungen)
  Geldfluss (CMF 20) 30 %    Chaikin Money Flow: schließt der ETF bei hohem Umsatz oben in der
                             Tagesspanne, fließt Geld hinein; schließt er unten, fließt es ab

Daraus ein Geldfluss-Wert von −100 (starker Abfluss) bis +100 (starker Zufluss), dazu die Lage im
Rotations-Kreislauf (führend → schwächer werdend → Nachzügler → erholend → führend; wie ein
Relative-Rotation-Graph) und die Veränderung zur Vorwoche.

Ergebnis: data/sectors.json {updated, asOf, bench, items: [...], sec: {Yahoo-Sektor: ETF}, ind: {tk: ETF}, secTk: {tk: ETF}}
Läuft im Eilmeldungs-Ablauf, rechnet aber höchstens einmal pro Stunde neu (SECTORS_FORCE=1 erzwingt).
Nur Standardbibliothek. Keine Anlageberatung.
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "sectors.json")
UA = {"User-Agent": "Mozilla/5.0 (aktien-scanner; GitHub Actions)"}
MIN_AGE_MIN = 55   # so oft (Minuten) wird höchstens neu gerechnet

BENCH = "SPY"
# 11 Sektoren des S&P 500 (Yahoo-Sektorname → SPDR-ETF)
SECTORS = [
    ("XLK", "Technologie", "Technology"),
    ("XLC", "Kommunikation & Medien", "Communication Services"),
    ("XLY", "Zyklischer Konsum", "Consumer Cyclical"),
    ("XLF", "Finanzen", "Financial Services"),
    ("XLV", "Gesundheit", "Healthcare"),
    ("XLI", "Industrie", "Industrials"),
    ("XLE", "Energie", "Energy"),
    ("XLB", "Rohstoffe & Chemie", "Basic Materials"),
    ("XLP", "Basiskonsum", "Consumer Defensive"),
    ("XLU", "Versorger", "Utilities"),
    ("XLRE", "Immobilien", "Real Estate"),
]
# Branchen (feiner als Sektoren) – passend zu den Werten der Watchlist
INDUSTRIES = [
    ("SMH", "Halbleiter"),
    ("IGV", "Software"),
    ("CIBR", "Cybersecurity"),
    ("FDN", "Internet"),
    ("QTUM", "Quantencomputer"),
    ("ITA", "Luftfahrt & Rüstung"),
    ("PAVE", "Infrastruktur & Bau"),
    ("ARKF", "Fintech"),
    ("BITQ", "Krypto-Firmen"),
    ("WGMI", "Bitcoin-Miner"),
    ("XBI", "Biotech"),
    ("KRE", "Regionalbanken"),
    ("KIE", "Versicherungen"),
    ("JETS", "Fluggesellschaften"),
    ("XRT", "Einzelhandel"),
    ("XOP", "Öl & Gas"),
    ("GDX", "Goldminen"),
    ("URA", "Uran & Kernkraft"),
    ("TAN", "Solar"),
]
# Yahoo-Branche (profile.json → ind) → Branchen-ETF
IND_MAP = {
    "Semiconductors": "SMH", "Semiconductor Equipment & Materials": "SMH",
    "Software - Infrastructure": "IGV", "Software - Application": "IGV",
    "Internet Content & Information": "FDN", "Internet Retail": "FDN",
    "Aerospace & Defense": "ITA",
    "Engineering & Construction": "PAVE", "Building Products & Equipment": "PAVE",
    "Credit Services": "ARKF",
    "Biotechnology": "XBI",
    "Banks - Regional": "KRE",
    "Insurance - Diversified": "KIE", "Insurance - Property & Casualty": "KIE", "Insurance - Life": "KIE",
    "Airlines": "JETS",
    "Specialty Retail": "XRT", "Apparel Retail": "XRT", "Department Stores": "XRT",
    "Oil & Gas E&P": "XOP", "Oil & Gas Integrated": "XOP",
    "Gold": "GDX",
    "Uranium": "URA",
    "Solar": "TAN",
}
# Einzelwerte, bei denen die Yahoo-Branche in die Irre führt
TK_MAP = {
    "FTNT": "CIBR", "NET": "CIBR", "S": "CIBR", "PANW": "CIBR", "CRWD": "CIBR", "ZS": "CIBR", "OKTA": "CIBR",
    "AKAM": "CIBR", "CHKP": "CIBR",
    "MARA": "WGMI", "RIOT": "WGMI", "CLSK": "WGMI", "HIVE": "WGMI", "IREN": "WGMI", "CORZ": "WGMI",
    "COIN": "BITQ", "GLXY": "BITQ", "HOOD": "ARKF",
    "IONQ": "QTUM", "RGTI": "QTUM", "QBTS": "QTUM",
    "SNDK": "SMH",
}
# Nasdaq-100-Werte außerhalb der Watchlist (kein Yahoo-Profil): Sektor-ETF und ggf. Branchen-ETF
NDX = {
    "XLK": "MSFT ADBE ADSK INTU SNPS CDNS ROP WDAY APP TRI PLTR CRWD PANW TER WDC STX LITE KLAC QCOM ADI MCHP "
           "TXN MPWR AVGO NXPI ARM",
    "XLC": "CMCSA TTWO META GOOG TMUS",
    "XLY": "ROST SBUX ORLY BKNG MAR MELI ABNB DASH PDD SHOP",
    "XLP": "MNST COST WMT PEP MDLZ KDP CCEP",
    "XLV": "AMGN REGN IDXX VRTX GILD ISRG ALNY DXCM MRNA GEHC",
    "XLI": "PCAR CTAS PAYX FAST ODFL CPRT ADP CSX HON FER HONA SPCX",
    "XLU": "AEP XEL EXC CEG",
    "XLE": "FANG BKR",
    "XLB": "LIN",
    "XLF": "PYPL MSTR",
}
NDX_IND = {
    "SMH": "KLAC QCOM ADI MCHP TXN MPWR AVGO NXPI ARM TER",
    "IGV": "MSFT ADBE ADSK INTU SNPS CDNS ROP WDAY APP PLTR",
    "CIBR": "CRWD PANW",
    "FDN": "META GOOG BKNG ABNB DASH MELI PDD SHOP",
    "XBI": "AMGN REGN VRTX GILD ALNY MRNA",
    "ARKF": "PYPL", "BITQ": "MSTR", "XOP": "FANG", "ITA": "HONA SPCX", "XRT": "ROST ORLY",
}
NDX_SEC = {tk: e for e, l in NDX.items() for tk in l.split()}
NDX_IND = {tk: e for e, l in NDX_IND.items() for tk in l.split()}
W = {"r1m": 30, "r3m": 25, "r1w": 15, "cmf": 30}


def load(n, d):
    try:
        with open(os.path.join(DATA, n), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return d


def get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise last


def ohlcv(sym):
    """Tageskerzen 1 Jahr: [(datum, hoch, tief, schluss, volumen)]. Der laufende Tag ist während des Handels dabei."""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) + "?range=1y&interval=1d"
    res = get_json(url)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = []
    for t, h, lo, c, v in zip(res.get("timestamp") or [], q.get("high") or [], q.get("low") or [],
                              q.get("close") or [], q.get("volume") or []):
        if c is None or h is None or lo is None:
            continue
        rows.append((datetime.fromtimestamp(t, timezone.utc).date().isoformat(), h, lo, c, v or 0))
    if len(rows) < 80:
        raise ValueError("zu wenige Kursdaten")
    return rows


def cmf_at(rows, i, n=20):
    """Chaikin Money Flow über n Tage bis Index i (−1 … +1)."""
    mfv = vol = 0.0
    for h, lo, c, v in ((r[1], r[2], r[3], r[4]) for r in rows[i - n + 1:i + 1]):
        if h > lo and v:
            mfv += ((c - lo) - (h - c)) / (h - lo) * v
            vol += v
    return mfv / vol if vol else 0.0


def flow_at(rs, rows, i):
    """Geldfluss-Wert (−100 … +100) am Index i. rs = Kursverhältnis ETF/SPY, gleich lang wie rows."""
    r = lambda k: (rs[i] / rs[i - k] - 1) * 100  # noqa: E731
    p = {"r1m": math.tanh(r(21) / 5), "r3m": math.tanh(r(63) / 10), "r1w": math.tanh(r(5) / 2.5),
         "cmf": math.tanh(cmf_at(rows, i) / 0.15)}
    return max(-100, min(100, round(sum(W[k] * v for k, v in p.items())))), p


def label(s):
    return "starker Zufluss" if s >= 35 else "Zufluss" if s >= 12 else "neutral" if s > -12 else \
        "Abfluss" if s > -35 else "starker Abfluss"


def analyse(sym, rows, bench):
    """Kennzahlen eines ETF im Vergleich zu SPY (an gemeinsamen Handelstagen)."""
    bm = {r[0]: r[3] for r in bench}
    rows = [r for r in rows if r[0] in bm]
    if len(rows) < 80:
        return None
    rs = [r[3] / bm[r[0]] for r in rows]
    c = [r[3] for r in rows]
    n = len(rows) - 1
    score, parts = flow_at(rs, rows, n)
    series = [(rows[i][0], flow_at(rs, rows, i)[0]) for i in range(64, n + 1)]
    hist = [v for _, v in series[-30:]]                                         # letzte 30 Tage für die Mini-Kurve
    # Seit wann gilt die aktuelle Phase (Zufluss / ausgeglichen / Abfluss)?
    st = lambda v: 1 if v >= 12 else -1 if v <= -12 else 0  # noqa: E731
    j = len(series) - 1
    while j > 0 and st(series[j - 1][1]) == st(series[-1][1]):
        j -= 1
    since = series[j][0] if j > 0 else None
    f20 = series[-21][1] if len(series) > 20 else None
    prev5 = hist[-6] if len(hist) > 5 else None
    # Rotations-Lage wie im Relative-Rotation-Graph: RS über/unter seinem 50-Tage-Schnitt und Richtung über 10 Tage
    sma = lambda a, k, j: sum(a[j - k + 1:j + 1]) / k  # noqa: E731
    ratio = rs[n] / sma(rs, 50, n) * 100
    ratio10 = rs[n - 10] / sma(rs, 50, n - 10) * 100
    mom = ratio - ratio10
    quad = ("führend" if mom >= 0 else "schwächer werdend") if ratio >= 100 else ("erholend" if mom >= 0 else "Nachzügler")
    pct = lambda k: round((c[n] / c[n - k] - 1) * 100, 2)  # noqa: E731
    rel = lambda k: round((rs[n] / rs[n - k] - 1) * 100, 2)  # noqa: E731
    dv = [r[3] * r[4] for r in rows]
    base = [x for x in dv[-55:-5] if x]
    rvol5 = round(sum(dv[-5:]) / 5 / (sum(base) / len(base)), 2) if base and all(dv[-5:]) else None
    d5 = score - prev5 if prev5 is not None else None
    trend = None
    if d5 is not None:
        if prev5 < 0 <= score and d5 >= 10:
            trend = "dreht ins Plus"
        elif prev5 > 0 >= score and d5 <= -10:
            trend = "dreht ins Minus"
        elif d5 >= 15:
            trend = "nimmt zu"
        elif d5 <= -15:
            trend = "nimmt ab"
    return {"k": sym, "score": score, "lbl": label(score), "trend": trend, "d5": d5, "q": quad,
            "rsr": round(ratio, 2), "rsm": round(mom, 2),
            "p1w": pct(5), "p1m": pct(21), "p3m": pct(63), "r1w": rel(5), "r1m": rel(21), "r3m": rel(63),
            "cmf": round(cmf_at(rows, n), 3), "rvol5": rvol5, "px": round(c[n], 2), "asOf": rows[n][0],
            "parts": {k: round(v * W[k]) for k, v in parts.items()}, "hist": hist,
            "since": since, "f20": f20}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(timezone.utc)
    old = load("sectors.json", {})
    if old.get("updated") and not os.environ.get("SECTORS_FORCE"):
        age = (now - datetime.fromisoformat(old["updated"])).total_seconds() / 60
        if age < MIN_AGE_MIN:
            print(f"Branchen-Geldfluss ist {age:.0f} Min. alt – nichts zu tun.")
            return
    try:
        bench = ohlcv(BENCH)
    except Exception as e:  # noqa: BLE001
        print(f"✗ {BENCH} nicht geladen: {e} – letzter Stand bleibt")
        return
    items, failed = [], []
    for typ, lst in (("sektor", [(k, n) for k, n, _ in SECTORS]), ("branche", INDUSTRIES)):
        for sym, name in lst:
            try:
                a = analyse(sym, ohlcv(sym), bench)
            except Exception as e:  # noqa: BLE001
                print(f"  ✗ {sym}: {e}")
                failed.append(sym)
                a = None
            if a:
                a.update(n=name, typ=typ)
                items.append(a)
                print(f"  ✓ {sym:5} {name:24} {a['score']:+4d} {a['lbl']:16} {a['q']}")
            time.sleep(0.3)
    if len(items) < 5:
        print("Zu wenige ETFs geladen – letzter Stand bleibt.")
        return
    items.sort(key=lambda x: -x["score"])
    for i, x in enumerate(items):
        x["rank"] = i + 1
    old_rank = {x["k"]: i + 1 for i, x in enumerate(sorted((x for x in items if x.get("f20") is not None), key=lambda x: -x["f20"]))}
    for x in items:
        if x["k"] in old_rank:
            x["rk20"] = old_rank[x["k"]] - x["rank"]          # > 0: so viele Plätze in ~4 Wochen gutgemacht
    have = {x["k"] for x in items}
    # Zuordnung Aktie → Branchen-ETF (aus Yahoo-Profil, Sonderfälle per Hand)
    prof = load("profile.json", {})
    tks = set(load("prices.json", {}).get("stocks", {})) | {d["tk"] for d in load("discover.json", {}).get("items", [])}
    ind, sec_tk = {}, {}
    for tk in sorted(tks):
        e = TK_MAP.get(tk) or IND_MAP.get((prof.get(tk) or {}).get("ind")) or NDX_IND.get(tk)
        if e in have:
            ind[tk] = e
        if not (prof.get(tk) or {}).get("sec") and NDX_SEC.get(tk) in have:
            sec_tk[tk] = NDX_SEC[tk]
    res = {"updated": now.isoformat(timespec="minutes"), "asOf": bench[-1][0], "bench": BENCH,
           "benchP": {"p1w": round((bench[-1][3] / bench[-6][3] - 1) * 100, 2),
                      "p1m": round((bench[-1][3] / bench[-22][3] - 1) * 100, 2),
                      "p3m": round((bench[-1][3] / bench[-64][3] - 1) * 100, 2)},
           "weights": W, "items": items, "failed": failed,
           "sec": {y: k for k, _, y in SECTORS if k in have}, "ind": ind, "secTk": sec_tk}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
    top = [f"{x['n']} {x['score']:+d}" for x in items[:3]]
    low = [f"{x['n']} {x['score']:+d}" for x in items[-3:]]
    print(f"Fertig: {len(items)} ETFs, {len(failed)} Fehler. Zufluss: {', '.join(top)} · Abfluss: {', '.join(low)}")


if __name__ == "__main__":
    main()
