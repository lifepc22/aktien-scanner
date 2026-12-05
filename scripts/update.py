#!/usr/bin/env python3
"""Aktien-Scanner: Kursdaten aktualisieren.

Holt Tageskurse (1 Jahr) von Yahoo Finance und Earnings-Termine von Finnhub
und schreibt:
  data/prices.json   – Kurs, Tagesänderung, 52-Wochen-Hoch/Tief, Verlauf je Ticker
  data/signals.json  – kurze Signal-Liste (Setups, Trendbrüche, Earnings <= 7 Tage)

Nur Standardbibliothek, keine pip-Pakete nötig.
Umgebungsvariable FINNHUB_KEY (optional): ohne Key fehlen nur die Earnings-Termine.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
WATCHLIST = os.path.join(DATA, "watchlist.json")
UA = {"User-Agent": "Mozilla/5.0 (aktien-scanner; GitHub Actions)"}

HIST_DAYS = 60          # so viele Handelstage gehen an die Webseite (Chart, RSI, SMA 20/50)
EARN_WINDOW = 7         # Earnings-Warnung, wenn Termin in <= 7 Tagen
SETUP_NEAR_HIGH = 0.05  # Setup: Kurs höchstens 5 % unter dem 52-Wochen-Hoch


def get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (i + 1))
    raise last


def sma(vals, k):
    return sum(vals[-k:]) / k if len(vals) >= k else None


def yahoo_history(symbol):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + "?range=1y&interval=1d")
    j = get_json(url)
    res = j["chart"]["result"][0]
    ts = res.get("timestamp") or []
    closes = res["indicators"]["quote"][0].get("close") or []
    meta = res.get("meta", {})
    div = 100.0 if meta.get("currency") in ("GBp", "GBX", "ZAc", "ILA") else 1.0  # Pence -> Pfund
    rows = [(datetime.fromtimestamp(t, timezone.utc).date(), c / div)
            for t, c in zip(ts, closes) if c is not None]
    if div != 1.0:
        meta = dict(meta, currency={"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}[meta["currency"]])
    if len(rows) < 2:
        raise ValueError("zu wenige Kursdaten")
    return rows, meta


def finnhub_earnings(key, start, end):
    if not key:
        return {}
    url = ("https://finnhub.io/api/v1/calendar/earnings?"
           + urllib.parse.urlencode({"from": start.isoformat(), "to": end.isoformat(), "token": key}))
    try:
        j = get_json(url)
    except Exception as e:  # noqa: BLE001
        print(f"  ! Finnhub nicht erreichbar: {e}")
        return {}
    out = {}
    for e in j.get("earningsCalendar", []):
        sym, d = e.get("symbol"), e.get("date")
        if sym and d and (sym not in out or d < out[sym]):
            out[sym] = d
    return out


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]

    today = date.today()
    key = os.environ.get("FINNHUB_KEY", "").strip()
    earnings = finnhub_earnings(key, today, today + timedelta(days=30))
    print(f"Finnhub: {'Key gesetzt' if key else 'kein Key'}, {len(earnings)} Earnings-Termine in 30 Tagen")

    prices, signals, failed = {}, [], []
    for item in wl:
        tk, ysym = item["tk"], item.get("yahoo", item["tk"])
        try:
            rows, meta = yahoo_history(ysym)
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ {tk} ({ysym}): {e}")
            failed.append(tk)
            continue
        closes = [c for _, c in rows]
        last, prev = closes[-1], closes[-2]
        s50, s200 = sma(closes, 50), sma(closes, 200)
        p50, p200 = sma(closes[:-1], 50), sma(closes[:-1], 200)
        hi, lo = max(closes), min(closes)
        chg = (last / prev - 1) * 100
        earn = earnings.get(item.get("finnhub", tk))

        prices[tk] = {
            "price": round(last, 4),
            "chg": round(chg, 2),
            "hi52": round(hi, 4),
            "lo52": round(lo, 4),
            "sma50": round(s50, 4) if s50 else None,
            "sma200": round(s200, 4) if s200 else None,
            "asOf": rows[-1][0].isoformat(),
            "currency": meta.get("currency"),
            "earn": earn,
            "hist": [[d.strftime("%d.%m"), round(c, 4)] for d, c in rows[-HIST_DAYS:]],
        }
        print(f"  ✓ {tk:6} {ysym:10} Yahoo {rows[-1][0]}  {last:.2f} ({chg:+.2f} %)")

        name = item.get("name", tk)
        # Setup: Aufwärtstrend (Kurs > SMA50 > SMA200) und nah am 52-Wochen-Hoch
        if s50 and s200 and last > s50 > s200 and last >= hi * (1 - SETUP_NEAR_HIGH):
            signals.append({"tk": tk, "name": name, "type": "setup",
                            "text": f"Setup: {(last / hi - 1) * 100:+.1f} % zum 52W-Hoch, über SMA 50/200"})
        # Trendbruch: heute unter SMA 50 bzw. SMA 200 geschlossen, gestern noch darüber
        if s50 and p50 and prev >= p50 and last < s50:
            signals.append({"tk": tk, "name": name, "type": "trendbruch",
                            "text": f"Trendbruch: Schluss unter SMA 50 ({s50:.2f})"})
        if s200 and p200 and prev >= p200 and last < s200:
            signals.append({"tk": tk, "name": name, "type": "trendbruch",
                            "text": f"Trendbruch: Schluss unter SMA 200 ({s200:.2f})"})
        if earn:
            days = (date.fromisoformat(earn) - today).days
            if 0 <= days <= EARN_WINDOW:
                signals.append({"tk": tk, "name": name, "type": "earnings",
                                "text": f"Earnings am {date.fromisoformat(earn).strftime('%d.%m.%Y')} (in {days} Tagen)"})
        time.sleep(0.3)

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "prices.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now, "source": "Yahoo Finance", "stocks": prices}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA, "signals.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now, "count": len(signals), "signals": signals, "failed": failed},
                  f, ensure_ascii=False, indent=1)

    print(f"\nFertig: {len(prices)} Kurse von Yahoo, {len(failed)} Fehler {failed or ''}, {len(signals)} Signale")
    if wl and not prices:
        sys.exit("Keine Kurse geladen – Abbruch.")


if __name__ == "__main__":
    main()
