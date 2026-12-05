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

HIST_DAYS = 125         # so viele Handelstage (~6 Monate) gehen an die Webseite (Chart, RSI, SMA 20/50)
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


def rsi14(c):
    if len(c) < 15:
        return None
    g = l = 0.0
    for i in range(len(c) - 14, len(c)):
        d = c[i] - c[i - 1]
        if d > 0:
            g += d
        else:
            l -= d
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)


def fmt(x, nd=2):
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


MARKET = [("^NDX", "Nasdaq 100"), ("^GSPC", "S&P 500"), ("^GDAXI", "DAX"), ("^VIX", "VIX")]

LEVELS = ["danger", "warn", "buy", "watch", "hold"]
LABELS = {
    "danger": "🚨 Dringend: Verkauf / Stop prüfen",
    "warn": "⚠️ Warnung: absichern",
    "buy": "🚀 Chance: Einstieg prüfen",
    "watch": "👀 Beobachten",
    "hold": "➖ Keine Aktion",
}


def assess(closes, earn_days):
    """Regelbasierte Handlungsidee aus Kursverlauf (keine Anlageberatung)."""
    last, prev = closes[-1], closes[-2]
    s50, s200 = sma(closes, 50), sma(closes, 200)
    p50, p200 = sma(closes[:-1], 50), sma(closes[:-1], 200)
    hi = max(closes)
    chg = (last / prev - 1) * 100
    dd = (last / hi - 1) * 100
    r = rsi14(closes)
    p20 = (last / closes[-21] - 1) * 100 if len(closes) > 21 else None
    why = {k: [] for k in LEVELS}
    ideas = []
    stop = None

    up = bool(s50 and s200 and s50 > s200 and last > s200)
    down = bool(s50 and s200 and s50 < s200 and last < s200)
    br200 = bool(s200 and p200 and prev >= p200 and last < s200)
    br50 = bool(s50 and p50 and prev >= p50 and last < s50)
    death = bool(s50 and s200 and p50 and p200 and p50 >= p200 and s50 < s200)
    golden = bool(s50 and s200 and p50 and p200 and p50 <= p200 and s50 > s200)

    # 🚨 dringend
    if br200:
        why["danger"].append("Schluss unter SMA 200 – langfristiger Trend gebrochen")
    if death:
        why["danger"].append("Death Cross: SMA 50 fällt unter SMA 200")
    if s50 and last < s50 and chg <= -7:
        why["danger"].append(f"Kurssturz {fmt(chg, 1)} % unter SMA 50")
    if down and dd <= -35:
        why["danger"].append(f"Abwärtstrend, {fmt(abs(dd), 0)} % unter 52W-Hoch")
    if why["danger"]:
        ideas.append("Verkauf oder engen Stop prüfen, keine Nachkäufe")

    # ⚠️ Warnung
    if br50 and not br200:
        why["warn"].append("Schluss unter SMA 50 – kurzfristiger Trend gebrochen")
        if s200 and last > s200:
            ideas.append(f"Stop nachziehen, nächste Unterstützung SMA 200 ({fmt(s200)})")
    if earn_days is not None and 0 <= earn_days <= EARN_WINDOW:
        when = "heute" if earn_days == 0 else "morgen" if earn_days == 1 else f"in {earn_days} Tagen"
        why["warn"].append(f"Quartalszahlen {when} – große Kurssprünge möglich")
        ideas.append("Vor den Zahlen Positionsgröße prüfen bzw. absichern")
    if r is not None and r >= 78:
        why["warn"].append(f"RSI {fmt(r, 0)}: stark überkauft")
        ideas.append("Teilgewinne oder Stop nachziehen prüfen")
    if down and not why["danger"]:
        why["warn"].append("Unter SMA 200 im Abwärtstrend")
        ideas.append("Nicht nachkaufen, Erholung bis SMA 200 abwarten")

    # 🚀 Chance
    if up and last > s50 and last >= hi * (1 - SETUP_NEAR_HIGH) and (r is None or r < 78):
        why["buy"].append("Neues 52W-Hoch – Ausbruch" if dd > -0.05 else
                          f"Aufwärtstrend, {fmt(abs(dd), 1)} % unter 52W-Hoch")
    if golden:
        why["buy"].append("Golden Cross: SMA 50 steigt über SMA 200")
    if why["buy"] and not why["danger"]:
        stop = max(s50 or 0, last * 0.92)
        ideas.append(f"Einstieg/Aufstocken prüfen, Stop-Idee {fmt(stop)} ({fmt((stop / last - 1) * 100, 1)} %)")

    # 👀 beobachten
    if up and s50 and -2 <= (last / s50 - 1) * 100 <= 3 and not br50:
        why["watch"].append("Rücksetzer an SMA 50 im Aufwärtstrend")
        ideas.append("Auf Drehen nach oben achten – möglicher Einstieg")

    lvl = next((k for k in LEVELS[:-1] if why[k]), "hold")
    reasons = [w for k in LEVELS[:-1] for w in why[k]]
    if lvl == "hold":
        reasons = ["Aufwärtstrend intakt" if up else "Abwärtstrend" if down else "Seitwärts / kein klares Signal"]
        ideas = ["Halten bzw. abwarten"]
    return {
        "lvl": lvl, "label": LABELS[lvl], "why": reasons, "idea": ideas[0] if ideas else "",
        "stop": round(stop, 4) if stop else None,
        "rsi": round(r, 1) if r is not None else None,
        "p20": round(p20, 2) if p20 is not None else None,
        "dd": round(dd, 2), "trend": "auf" if up else "ab" if down else "seitwärts",
    }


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

    old_stocks = {}
    try:
        with open(os.path.join(DATA, "prices.json"), encoding="utf-8") as f:
            old_stocks = json.load(f).get("stocks", {})
    except Exception:  # noqa: BLE001
        pass

    market = {}
    for sym, label in MARKET:
        try:
            rows, meta = yahoo_history(sym)
            c = [x for _, x in rows]
            market[label] = {"price": round(c[-1], 2), "chg": round((c[-1] / c[-2] - 1) * 100, 2),
                             "asOf": rows[-1][0].isoformat()}
            print(f"  ✓ Markt {label}: {c[-1]:.2f}")
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ Markt {label}: {e}")

    prices, signals, failed, actions = {}, [], [], []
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
        earn_days = (date.fromisoformat(earn) - today).days if earn else None
        act = assess(closes, earn_days)
        # "neu" = Stufe anders als am vorherigen Handelstag (Wiederholungslauf am selben Tag behält den Vergleich)
        o = old_stocks.get(tk) or {}
        oa = o.get("action") or {}
        prev_lvl = oa.get("prevLvl") if o.get("asOf") == rows[-1][0].isoformat() else oa.get("lvl")
        act["prevLvl"] = prev_lvl
        act["new"] = prev_lvl != act["lvl"]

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
            "action": act,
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
        if act["lvl"] != "hold":
            actions.append({"tk": tk, "name": name, **{k: act[k] for k in ("lvl", "label", "why", "idea", "stop", "new")}})
        time.sleep(0.3)

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "prices.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now, "source": "Yahoo Finance", "market": market, "stocks": prices}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA, "signals.json"), "w", encoding="utf-8") as f:
        order = {k: i for i, k in enumerate(LEVELS)}
        actions.sort(key=lambda a: order[a["lvl"]])
        json.dump({"updated": now, "count": len(signals), "signals": signals, "actions": actions,
                   "note": "Regelbasierte Signale aus Kursdaten, keine Anlageberatung.", "failed": failed},
                  f, ensure_ascii=False, indent=1)

    print(f"\nFertig: {len(prices)} Kurse von Yahoo, {len(failed)} Fehler {failed or ''}, {len(signals)} Signale, "
          + ", ".join(f"{sum(a['lvl'] == k for a in actions)} {k}" for k in LEVELS[:-1]))
    if wl and not prices:
        sys.exit("Keine Kurse geladen – Abbruch.")


if __name__ == "__main__":
    main()
