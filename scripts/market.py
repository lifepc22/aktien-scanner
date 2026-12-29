#!/usr/bin/env python3
"""Aktien-Scanner: Marktumfeld-Ampel (Rückenwind / gemischt / Gegenwind).

Kostenlose Quellen: Yahoo Finance (VIX, S&P 500, Nasdaq 100, US-Zinsen) und FRED der US-Notenbank
St. Louis (Zinskurve, Risikoaufschläge, Arbeitslosigkeit, Inflation, Leitzins, Erstanträge) – ohne Schlüssel.
Antwortet FRED nicht, kommen Zinskurve, Leitzins, Arbeitslosenquote und Inflation direkt von
US-Finanzministerium, New York Fed und BLS.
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
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "market.json")
PT = {"g": 2, "a": 1, "r": 0}


def de(x, nd=2):
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


FRED_DOWN = []
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
SRC = {}   # Reihe -> tatsächlich genutzte Quelle (FRED oder Ersatz)


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fred_get(sid):
    """FRED lässt von Rechenzentren aus (GitHub) Anfragen mit Browser- oder eigener Kennung ins Leere laufen
    (Timeout); mit der Standard-Kennung von requests antwortet es. Deshalb hier keinen User-Agent setzen."""
    import requests                       # kommt mit yfinance
    r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": sid}, timeout=25)
    r.raise_for_status()
    return r.text


def fred_csv(sid):
    if FRED_DOWN:
        raise RuntimeError("FRED antwortet gerade nicht")
    for i in range(2):
        try:
            rows = list(csv.reader(io.StringIO(fred_get(sid))))[1:]
            break
        except Exception:  # noqa: BLE001
            if i == 1:
                FRED_DOWN.append(sid)     # nicht jede weitere Reihe warten lassen
                raise
            time.sleep(3)
    out = []
    for row in rows:
        try:
            out.append((row[0], float(row[1])))
        except (ValueError, IndexError):
            pass
    if not out:
        raise RuntimeError("FRED lieferte keine Werte")
    return out


# --- Ersatzquellen (kostenlos, ohne Schlüssel), falls FRED nicht antwortet ---
def treasury_curve():
    """10 J. minus 2 J. aus den täglichen Zinsdaten des US-Finanzministeriums."""
    out = {}
    y = datetime.now(timezone.utc).year
    for yr in (y - 1, y):
        txt = get("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                  f"daily-treasury-rates.csv/{yr}/all?type=daily_treasury_yield_curve"
                  f"&field_tdr_date_value={yr}&page&_format=csv")
        for r in csv.DictReader(io.StringIO(txt)):
            try:
                m, d, yy = r["Date"].split("/")
                out[f"{yy}-{m}-{d}"] = round(float(r["10 Yr"]) - float(r["2 Yr"]), 2)
            except (KeyError, ValueError):
                pass
    return sorted(out.items())


def nyfed_effr():
    """Effektiver Leitzins (EFFR) direkt von der New York Fed."""
    end = datetime.now(timezone.utc).date()
    start = end.replace(year=end.year - 1)
    j = json.loads(get("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json"
                       f"?startDate={start}&endDate={end}"))
    return sorted((r["effectiveDate"], float(r["percentRate"])) for r in j.get("refRates", []))


def bls(series):
    """Monatsreihe vom US-Arbeitsministerium (BLS), öffentliche API ohne Schlüssel."""
    j = json.loads(get(f"https://api.bls.gov/publicAPI/v1/timeseries/data/{series}"))
    if j.get("status") != "REQUEST_SUCCEEDED":
        raise RuntimeError(f"BLS: {j.get('message') or j.get('status')}")
    out = []
    for r in j["Results"]["series"][0]["data"]:
        if r["period"].startswith("M") and r["period"] != "M13":
            try:
                out.append((f"{r['year']}-{r['period'][1:]}-01", float(r["value"])))
            except ValueError:
                pass
    return sorted(out)


FALLBACK = {"T10Y2Y": ("US-Finanzministerium", treasury_curve),
            "DFF": ("New York Fed", nyfed_effr),
            "UNRATE": ("BLS", lambda: bls("LNS14000000")),
            "CPIAUCSL": ("BLS", lambda: bls("CUSR0000SA0"))}


def fred(sid):
    """FRED-Reihe als [(Datum, Wert)]; fällt FRED aus, wird – wo möglich – die Originalquelle gefragt."""
    try:
        out = fred_csv(sid)
        SRC[sid] = "FRED"
        return out
    except Exception as e:  # noqa: BLE001
        if sid not in FALLBACK:
            raise RuntimeError(f"FRED antwortet nicht ({e}) – letzter Stand bleibt") from None
        name, fn = FALLBACK[sid]
        out = fn()
        if not out:
            raise RuntimeError(f"weder FRED noch {name} lieferten Werte") from None
        print(f"  ~ {sid}: FRED nicht erreichbar, Ersatz {name} genutzt")
        SRC[sid] = name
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
            {"g": "normal", "a": "flach", "r": "invertiert – historisch ein Rezessions-Vorbote"}[st], d, SRC.get("T10Y2Y", "FRED"))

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
            s[-1][0], SRC.get("UNRATE", "FRED"))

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
            {"g": "im Rahmen", "a": "erhöht", "r": "hoch – Zinssenkungen unwahrscheinlich"}[st], s[-1][0], SRC.get("CPIAUCSL", "FRED"))

    def fed():
        s = fred("DFF")
        # Wert von vor ~3 Monaten über das Datum suchen (FRED: jeder Kalendertag, NY Fed: nur Handelstage)
        cut = (datetime.fromisoformat(s[-1][0]) - timedelta(days=91)).date().isoformat()
        last, ago = s[-1][1], ([v for d, v in s if d <= cut] or [s[0][1]])[-1]
        ch = last - ago
        st = "g" if ch < -0.2 else "r" if ch > 0.2 else "a"
        add("fed", "Leitzins Fed", st, f"{de(last, 2)} % ({'+' if ch >= 0 else ''}{de(ch, 2)} in 3 Monaten)",
            {"g": "Fed senkt", "a": "Fed wartet ab", "r": "Fed erhöht"}[st], s[-1][0], SRC.get("DFF", "FRED"))

    # Langsame Reihen (täglich/wöchentlich/monatlich) nicht bei jedem Lauf neu laden: schont
    # FRED/BLS (BLS erlaubt ohne Schlüssel nur 25 Abrufe am Tag) und spart Wartezeit, wenn FRED hängt.
    slow = {"curve": ("curve", 3), "hy": ("hy", 3), "fed": ("fed", 6), "claims": ("claims", 12),
            "jobs": ("unrate", 12), "cpi": ("cpi", 12)}
    prev = {i["k"]: i for i in old.get("items", []) if not i.get("stale")}
    for fn in (vix, spx, ndx, rates, curve, hy, jobs, claims, cpi, fed):
        k, max_h = slow.get(fn.__name__, (None, 0))
        o = prev.get(k)
        if o and o.get("got") and (now - datetime.fromisoformat(o["got"])).total_seconds() / 3600 < max_h:
            items.append(o)
            continue
        n = len(items)
        safe(fn)
        for i in items[n:]:
            i["got"] = now.isoformat(timespec="minutes")
    # Ausgefallene Indikatoren: letzten Stand (mit altem Datum) behalten
    have = {i["k"] for i in items}
    items += [dict(i, stale=True) for i in old.get("items", []) if i["k"] not in have]
    if not items:
        print("Keine Marktdaten erhalten – market.json bleibt unverändert.")
        sys.exit(0)
    # Veraltete Werte (Quelle ausgefallen) werden weiter angezeigt, zählen aber nicht in die Ampel
    live = [i for i in items if not i.get("stale")] or items
    score = sum(PT[i["st"]] for i in live) / len(live)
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
