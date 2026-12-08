"""Deutsche Börsenkurse (Xetra/Frankfurt, in Euro) und US-Vor-/Nachbörse für die Watchlist.

Quelle: Yahoo Finance (kostenlos). Läuft im Eilmeldungs-Ablauf (etwa alle 30 Min.).
Die Zuordnung US-Ticker -> deutsches Kürzel wird einmal gesucht und in data/de_symbols.json gemerkt.
Geprüft wird dabei, ob der Euro-Kurs zum Dollar-Kurs passt (max. 8 % Abweichung), damit keine
falsche Aktie gleichen Namens erwischt wird.

Ergebnis: data/de_quotes.json
  {updated, eurusd, q: {TK: {sym, ex, p, pc, t}}, us: {TK: {p, t, s}}}
  q  = deutscher Kurs in Euro (p), Vortagesschluss (pc), Zeit (t, ISO), Börse (ex)
  us = letzter US-Kurs inkl. Vor-/Nachbörse in $ (s = "pre" | "post" | "reg")
"""
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
UA = {"User-Agent": "Mozilla/5.0 (aktien-scanner; GitHub Actions)"}
EX_NAME = {"GER": "Xetra", "FRA": "Frankfurt", "STU": "Stuttgart", "BER": "Berlin",
           "MUN": "München", "DUS": "Düsseldorf", "HAM": "Hamburg", "TDG": "Tradegate"}
SUFFIX_ORDER = [".DE", ".F", ".SG", ".BE", ".MU", ".DU", ".HM"]


def get_json(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                print("Fehler", url[:90], e)
                return None
            time.sleep(2 + 2 * i)


def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def chart(sym, prepost=False):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym)
           + "?range=1d&interval=5m" + ("&includePrePost=true" if prepost else ""))
    j = get_json(url)
    try:
        res = j["chart"]["result"][0]
    except Exception:  # noqa: BLE001
        return None, None
    return res.get("meta", {}), res


def last_point(res):
    ts = res.get("timestamp") or []
    cl = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    for t, c in reversed(list(zip(ts, cl))):
        if c is not None:
            return t, c
    return None, None


def eurusd():
    meta, _ = chart("EURUSD=X")
    p = (meta or {}).get("regularMarketPrice")
    return p if p and 0.5 < p < 2 else None


def find_symbol(tk, name, usd_price, fx):
    want = usd_price / fx if fx else None
    cands = []
    for q in [name, tk]:
        j = get_json("https://query2.finance.yahoo.com/v1/finance/search?"
                     + urllib.parse.urlencode({"q": q, "quotesCount": 25, "newsCount": 0}))
        for x in (j or {}).get("quotes", []):
            s = x.get("symbol", "")
            suf = "." + s.split(".")[-1] if "." in s else ""
            if suf in SUFFIX_ORDER and x.get("quoteType") == "EQUITY" and s not in cands:
                cands.append(s)
        time.sleep(0.5)
    cands.sort(key=lambda s: SUFFIX_ORDER.index("." + s.split(".")[-1]))
    for s in cands[:6]:
        meta, _ = chart(s)
        p = (meta or {}).get("regularMarketPrice")
        if not p or (meta or {}).get("currency") != "EUR":
            continue
        if want and abs(p / want - 1) > 0.08:
            print(f"  {tk}: {s} passt nicht ({p} € vs. erwartet {want:.2f} €)")
            continue
        return s
    return None


def main():
    wl = load("watchlist.json", {}).get("tickers", [])
    prices = load("prices.json", {}).get("stocks", {})
    syms = load("de_symbols.json", {})
    fx = eurusd()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "eurusd": fx, "q": {}, "us": {}}
    new_lookups = 0
    for w in wl:
        tk = w["tk"]
        y = w.get("yahoo")
        if y and ("." in y or y[:1].isdigit()):
            continue  # Auslandswerte haben schon ihren Heimatkurs
        # US-Kurs inkl. Vor-/Nachbörse
        meta, res = chart(tk, prepost=True)
        if meta:
            t, c = last_point(res)
            if c and t:
                reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
                start, end = reg.get("start") or 0, reg.get("end") or 1e12
                if t < start:  # vor der heutigen Sitzung: Vorbörse (ab 4 Uhr NY) oder Nachbörse vom Vortag
                    st = "pre" if start - t <= 5.5 * 3600 else "post"
                else:
                    st = "post" if t >= end else "reg"
                out["us"][tk] = {"p": round(c, 4), "t": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds"), "s": st}
        # deutscher Kurs
        if tk not in syms:
            if new_lookups >= 15:
                continue
            usd = (prices.get(tk) or {}).get("price") or (meta or {}).get("regularMarketPrice")
            syms[tk] = find_symbol(tk, w.get("name") or tk, usd, fx) if usd else None
            new_lookups += 1
            print(f"{tk}: deutsches Kürzel {syms[tk]}")
        s = syms.get(tk)
        if not s:
            continue
        m, r = chart(s)
        if not m or not m.get("regularMarketPrice"):
            continue
        t = m.get("regularMarketTime") or 0
        out["q"][tk] = {"sym": s, "ex": EX_NAME.get(m.get("exchangeName"), m.get("exchangeName") or s.split(".")[-1]),
                        "p": m["regularMarketPrice"], "pc": m.get("chartPreviousClose") or m.get("previousClose"),
                        "t": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")}
        time.sleep(0.3)
    save("de_symbols.json", syms)
    save("de_quotes.json", out)
    print(f"Deutsche Kurse: {len(out['q'])}, US erweitert: {len(out['us'])}, EUR/USD {fx}")


if __name__ == "__main__":
    main()
