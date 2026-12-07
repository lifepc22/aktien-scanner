#!/usr/bin/env python3
"""Aktien-Scanner: Marktumfeld-Ampel (Rückenwind / gemischt / Gegenwind).

Kostenlose Quellen: Yahoo Finance (VIX, S&P 500, Nasdaq 100, US-Zinsen) und FRED der US-Notenbank
St. Louis (Zinskurve, Risikoaufschläge, Arbeitslosigkeit, Inflation, Leitzins, Erstanträge) – ohne Schlüssel.
Jeder Indikator bekommt grün/gelb/rot und ein eigenes Datum. Ergebnis: data/market.json.
Läuft im Eilmeldungs-Ablauf, schreibt aber höchstens alle 55 Minuten (MARKET_FORCE=1 sofort).
"""
import csv
import io
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "market.json")
PT = {"g": 2, "a": 1, "r": 0}


def de(x, nd=2):
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


FRED_DOWN = []


def fred(sid):
    if FRED_DOWN:
        raise RuntimeError("FRED antwortet gerade nicht – letzter Stand bleibt")
    req = urllib.request.Request(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}",
                                 headers={"User-Agent": "aktien-scanner/1.0"})
    for i in range(2):
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                rows = list(csv.reader(io.StringIO(r.read().decode("utf-8"))))[1:]
            break
        except Exception:  # noqa: BLE001
            if i == 1:
                FRED_DOWN.append(sid)     # nicht jede weitere Reihe warten lassen
                raise
            time.sleep(3)
    out = []
    for d, v in rows:
        try:
            out.append((d, float(v)))
        except ValueError:
            pass
    return out


def yhist(sym, period="1y"):
    import yfinance as yf
    h = yf.Ticker(sym).history(period=period)["Close"].dropna()
    return [(i.date().isoformat(), float(v)) for i, v in h.items()]


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(timezone.utc)
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
        age = (now - datetime.fromisoformat(old["updated"])).total_seconds() / 3600
    except Exception:  # noqa: BLE001
        old, age = {}, 99
    if age < 0.92 and os.environ.get("MARKET_FORCE") != "1":
        print(f"Marktumfeld ist {age * 60:.0f} Min. alt – nichts zu tun.")
        return
    items, errs = [], []

    def add(k, label, st, val, note, as_of, src):
        items.append({"k": k, "label": label, "st": st, "val": val, "note": note, "asOf": as_of, "src": src})

    def safe(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            errs.append(f"{fn.__name__}: {e}")
            print(f"  ! {fn.__name__}: {e}")

    def vix():
        h = yhist("^VIX", "3mo")
        d, v = h[-1]
        st = "g" if v < 18 else "a" if v < 25 else "r"
        add("vix", "Angstindex VIX", st, de(v, 1), {"g": "ruhig", "a": "nervös", "r": "Panik / hohe Unsicherheit"}[st], d, "Yahoo")

    def trend(sym, k, label):
        h = yhist(sym)
        c = [v for _, v in h]
        last, s50, s200 = c[-1], sum(c[-50:]) / 50, sum(c[-200:]) / min(200, len(c))
        st = "g" if last > s50 and last > s200 else "a" if last > s200 * 0.98 else "r"
        note = ("Aufwärtstrend (über 50- und 200-Tage-Linie)" if st == "g" else
                "Trend wackelt (unter der 50-Tage-Linie)" if last > s200 else
                "knapp unter der 200-Tage-Linie" if st == "a" else "Abwärtstrend (unter der 200-Tage-Linie)")
        add(k, label, st, f"{'+' if last >= s200 else ''}{de((last / s200 - 1) * 100, 1)} % zur 200-Tage-Linie", note, h[-1][0], "Yahoo")

    def spx():
        trend("^GSPC", "spx", "S&P 500 Trend")

    def ndx():
        trend("^NDX", "ndx", "Nasdaq 100 Trend")

    def rates():
        h = yhist("^TNX", "3mo")
        last, ago = h[-1][1], h[max(0, len(h) - 22)][1]
        ch = last - ago
        st = "r" if ch > 0.35 else "a" if ch > 0.15 else "g"
        add("y10", "US-Zins 10 Jahre", st, f"{de(last, 2)} % ({'+' if ch >= 0 else ''}{de(ch, 2)} in 1 Monat)",
            {"g": "Zinsen stabil oder fallend", "a": "Zinsen steigen", "r": "Zinsen steigen schnell – belastet Wachstumsaktien"}[st],
            h[-1][0], "Yahoo")

    def curve():
        d, v = fred("T10Y2Y")[-1]
        st = "r" if v < 0 else "a" if v < 0.3 else "g"
        add("curve", "Zinskurve (10 J. − 2 J.)", st, f"{'+' if v >= 0 else ''}{de(v, 2)} Pp.",
            {"g": "normal", "a": "flach", "r": "invertiert – historisch ein Rezessions-Vorbote"}[st], d, "FRED")

    def hy():
        d, v = fred("BAMLH0A0HYM2")[-1]
        st = "g" if v < 3.5 else "a" if v < 5 else "r"
        add("hy", "Risikoaufschlag Hochzins-Anleihen", st, f"{de(v, 2)} %",
            {"g": "Kreditmarkt entspannt", "a": "Kreditmarkt vorsichtig", "r": "Kreditstress"}[st], d, "FRED")

    def jobs():
        s = fred("UNRATE")
        v = [x for _, x in s]
        ma = [sum(v[i - 2:i + 1]) / 3 for i in range(2, len(v))]
        sahm = ma[-1] - min(ma[-13:-1])
        st = "r" if sahm >= 0.5 else "a" if sahm >= 0.3 else "g"
        add("unrate", "Arbeitslosenquote USA", st, f"{de(v[-1], 1)} % (Sahm-Wert {de(sahm, 2)})",
            {"g": "Arbeitsmarkt stabil", "a": "Arbeitsmarkt kühlt ab", "r": "Sahm-Regel ausgelöst – Rezessionsgefahr"}[st],
            s[-1][0], "FRED")

    def claims():
        s = fred("ICSA")
        v = [x for _, x in s]
        a4 = sum(v[-4:]) / 4
        low = min(sum(v[i - 3:i + 1]) / 4 for i in range(len(v) - 26, len(v)))
        r = a4 / low - 1
        st = "r" if r > 0.2 else "a" if r > 0.1 else "g"
        add("claims", "Erstanträge Arbeitslosenhilfe", st, f"{de(a4 / 1000, 0)} Tsd. (4-Wochen-Schnitt)",
            {"g": "niedrig", "a": "steigend", "r": "deutlich steigend"}[st], s[-1][0], "FRED")

    def cpi():
        s = fred("CPIAUCSL")
        yoy = (s[-1][1] / s[-13][1] - 1) * 100
        st = "g" if yoy <= 3 else "a" if yoy <= 4 else "r"
        add("cpi", "Inflation USA", st, f"{de(yoy, 1)} % zum Vorjahr",
            {"g": "im Rahmen", "a": "erhöht", "r": "hoch – Zinssenkungen unwahrscheinlich"}[st], s[-1][0], "FRED")

    def fed():
        s = fred("DFF")
        last, ago = s[-1][1], s[max(0, len(s) - 92)][1]
        ch = last - ago
        st = "g" if ch < -0.2 else "r" if ch > 0.2 else "a"
        add("fed", "Leitzins Fed", st, f"{de(last, 2)} % ({'+' if ch >= 0 else ''}{de(ch, 2)} in 3 Monaten)",
            {"g": "Fed senkt", "a": "Fed wartet ab", "r": "Fed erhöht"}[st], s[-1][0], "FRED")

    for fn in (vix, spx, ndx, rates, curve, hy, jobs, claims, cpi, fed):
        safe(fn)
    # Ausgefallene Indikatoren: letzten Stand (mit altem Datum) behalten
    have = {i["k"] for i in items}
    items += [dict(i, stale=True) for i in old.get("items", []) if i["k"] not in have]
    if not items:
        print("Keine Marktdaten erhalten – market.json bleibt unverändert.")
        sys.exit(0)
    score = sum(PT[i["st"]] for i in items) / len(items)
    st = "g" if score >= 1.4 else "a" if score >= 0.8 else "r"
    out = {"updated": now.isoformat(timespec="minutes"), "score": round(score, 2), "st": st,
           "label": {"g": "Rückenwind", "a": "gemischt", "r": "Gegenwind"}[st],
           "items": items, "errors": errs}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    for i in items:
        print(f"  {'🟢' if i['st'] == 'g' else '🟡' if i['st'] == 'a' else '🔴'} {i['label']}: {i['val']} – {i['note']} ({i['asOf']})")
    print(f"Marktumfeld: {out['label']} (Score {out['score']}/2, {len(items)} Indikatoren)")


if __name__ == "__main__":
    main()
