"""Deutsche Börsenkurse (Xetra/Frankfurt, in Euro) und US-Vor-/Nachbörse für die Watchlist.

Quelle: Yahoo Finance (kostenlos). Läuft im Eilmeldungs-Ablauf (etwa alle 30 Min.).
Die Zuordnung US-Ticker -> deutsches Kürzel wird einmal gesucht und in data/de_symbols.json gemerkt.
Geprüft wird dabei, ob der Euro-Kurs zum Dollar-Kurs passt (max. 12 % Abweichung), damit keine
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
from datetime import datetime, timedelta, timezone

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


def chart(sym, prepost=False, tries=3):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym)
           + "?range=1d&interval=5m" + ("&includePrePost=true" if prepost else ""))
    j = get_json(url, tries)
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


def search(q):
    j = get_json("https://query2.finance.yahoo.com/v1/finance/search?"
                 + urllib.parse.urlencode({"q": q, "quotesCount": 30, "newsCount": 0,
                                           "lang": "de-DE", "region": "DE"}))
    return [x.get("symbol", "") for x in (j or {}).get("quotes", [])
            if x.get("quoteType") == "EQUITY" and "." in x.get("symbol", "")]


def find_base(tk, name, usd_price, fx):
    """Sucht das deutsche Börsenkürzel (ohne Endung, z. B. MTE für Micron)."""
    want = usd_price / fx if fx else None
    bases = []
    for q in [name, tk, name.split(" ")[0]]:
        for s in search(q):
            b, suf = s.rsplit(".", 1)
            if "." + suf in SUFFIX_ORDER and b not in bases:
                bases.append(b)
        time.sleep(0.4)
    for b in [tk] + bases:  # oft ist das Kürzel gleich dem US-Ticker
        for suf in (".DE", ".F"):
            meta, _ = chart(b + suf, tries=1)
            p = (meta or {}).get("regularMarketPrice")
            if not p or (meta or {}).get("currency") != "EUR":
                continue
            if want and abs(p / want - 1) > 0.12:
                print(f"  {tk}: {b}{suf} passt nicht ({p} € vs. erwartet {want:.2f} €)")
                break
            return b
    return None


def main():
    wl = load("watchlist.json", {}).get("tickers", [])
    prices = load("prices.json", {}).get("stocks", {})
    syms = load("de_symbols.json", {})
    fx = eurusd()
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "eurusd": fx, "q": {}, "us": {}}
    new_lookups = 0
    today = datetime.now(timezone.utc).date().isoformat()
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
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
        # deutscher Kurs: Xetra (9–17:30 Uhr) und Frankfurt (8–22 Uhr), der jüngere gewinnt
        ent = syms.get(tk)
        if isinstance(ent, str):  # altes Format
            ent = {"b": ent.rsplit(".", 1)[0]}
        if (not ent or (not ent.get("b") and ent.get("tried", "") < week_ago)) and new_lookups < 20:
            usd = (meta or {}).get("regularMarketPrice") or (prices.get(tk) or {}).get("price")
            ent = {"b": find_base(tk, w.get("name") or tk, usd, fx) if usd else None, "tried": today}
            new_lookups += 1
            print(f"{tk}: deutsches Kürzel {ent['b']}")
        syms[tk] = ent
        if not ent or not ent.get("b"):
            continue
        best = None
        miss = ent.setdefault("miss", {})
        for suf in (".DE", ".F"):
            if miss.get(suf, "") >= week_ago:   # Börsenplatz gibt es für diesen Wert nicht (1x pro Woche neu prüfen)
                continue
            m, _ = chart(ent["b"] + suf, tries=2)
            if not m or not m.get("regularMarketPrice") or m.get("currency") != "EUR":
                if m is None:
                    miss[suf] = today
                continue
            miss.pop(suf, None)
            t = m.get("regularMarketTime") or 0
            if not best or t > best[0] + 120:
                best = (t, suf, m)
            time.sleep(0.2)
        if not best:
            continue
        t, suf, m = best
        out["q"][tk] = {"sym": ent["b"] + suf, "ex": EX_NAME.get(m.get("exchangeName"), m.get("exchangeName") or suf[1:]),
                        "p": m["regularMarketPrice"], "pc": m.get("chartPreviousClose") or m.get("previousClose"),
                        "t": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")}
    save("de_symbols.json", syms)
    save("de_quotes.json", out)
    print(f"Deutsche Kurse: {len(out['q'])}, US erweitert: {len(out['us'])}, EUR/USD {fx}")


if __name__ == "__main__":
    main()
