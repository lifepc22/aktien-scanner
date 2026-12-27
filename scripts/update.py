#!/usr/bin/env python3
"""Aktien-Scanner: Kursdaten aktualisieren.

Holt Tageskurse (1 Jahr) von Yahoo Finance und Earnings-Termine von Finnhub
und schreibt:
  data/prices.json   – Kurs, Tagesänderung, 52-Wochen-Hoch/Tief, Verlauf je Ticker
  data/charts/*.json – Chartdaten je Ticker: 2 Jahre Tageskurse + 5 Jahre Wochenkurse mit Volumen
  data/signals.json  – kurze Signal-Liste (Setups, Trendbrüche, Earnings <= 7 Tage)

Nur Standardbibliothek, keine pip-Pakete nötig.
Umgebungsvariable FINNHUB_KEY (optional): ohne Key fehlen nur die Earnings-Termine.
INTRADAY=1: Zwischenstand während des US-Handels (Eilmeldungs-Ablauf, etwa stündlich). Der laufende
Handelstag zählt dann als letzter (verzögerter) Kurs; Chartdateien und Finnhub-Bewertung werden nicht
neu geschrieben bzw. abgefragt (die Bewertung vom letzten Tageslauf bleibt), damit das Repository klein bleibt.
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

CHARTS = os.path.join(DATA, "charts")
HIST_DAYS = 125         # so viele Handelstage (~6 Monate) gehen an die Webseite (Chart, RSI, SMA 20/50)
EARN_WINDOW = 7         # Earnings-Warnung, wenn Termin in <= 7 Tagen
SETUP_NEAR_HIGH = 0.05  # Setup: Kurs höchstens 5 % unter dem 52-Wochen-Hoch
INTRADAY = os.environ.get("INTRADAY", "") == "1"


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


def rsi14(c, n=14):
    """RSI nach Wilder (Standard wie TradingView/Yahoo): geglättete Durchschnitte über die ganze Reihe."""
    if len(c) < n + 1:
        return None
    ag = sum(max(c[i] - c[i - 1], 0) for i in range(1, n + 1)) / n
    al = sum(max(c[i - 1] - c[i], 0) for i in range(1, n + 1)) / n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def rs_raw(c):
    """Relative Stärke nach IBD-Formel: 40 % letztes Quartal + je 20 % die drei Quartale davor (in %)."""
    if len(c) < 253:
        return None
    r = lambda k: c[-1] / c[-1 - k] - 1  # noqa: E731
    return round((0.4 * r(63) + 0.2 * r(126) + 0.2 * r(189) + 0.2 * r(252)) * 100, 1)


def minervini(c, spx_rs=None):
    """Minervini Trend Template (8 Kriterien) aus Tagesschlusskursen. c = mind. 1 Jahr, besser 2."""
    if len(c) < 221:
        return None
    last = c[-1]
    s50, s150, s200 = sma(c, 50), sma(c, 150), sma(c, 200)
    s200m = sma(c[:-21], 200)                     # SMA 200 vor einem Monat (21 Handelstage)
    y = c[-252:]
    hi, lo = max(y), min(y)
    rs = rs_raw(c)
    crit = [
        last > s150 and last > s200,
        s150 > s200,
        s200 > s200m,
        s50 > s150 and s50 > s200,
        last > s50,
        last >= lo * 1.30,
        last >= hi * 0.75,
        (rs > spx_rs) if (rs is not None and spx_rs is not None) else None,
    ]
    return {"c": crit, "n": sum(1 for x in crit if x), "of": sum(1 for x in crit if x is not None),
            "s50": round(s50, 4), "s150": round(s150, 4), "s200": round(s200, 4), "s200m": round(s200m, 4),
            "hi": round(hi, 4), "lo": round(lo, 4), "rs": rs, "spxRs": spx_rs}


LF_IN_MM, LF_OUT_MM, LF_BREAK, LF_STOP = 7, 5, 20, 0.10


def trend_signal(dates, c, spx):
    """Trendfolge-Signal „long“/„flat“ nach der Scanner-Regel (Minervini + Ausbruch), über die ganze Historie gerechnet.
    Einstieg: Trendvorlage mind. 7/8 und Schluss über dem höchsten Schluss der 20 Tage davor.
    Ausstieg: Trendvorlage unter 5/8 oder Schluss mehr als 10 % unter dem Einstiegskurs.
    Getestet 21.12.2026 an 137 Aktien über 4 Jahre (siehe Infoseite). spx = {datum: S&P-500-Schluss}."""
    n = len(c)
    if n < 300:
        return None
    cs = [0.0]
    for x in c:
        cs.append(cs[-1] + x)
    sm = lambda i, k: (cs[i + 1] - cs[i + 1 - k]) / k if i + 1 >= k else None  # noqa: E731
    sp = [spx.get(d) for d in dates]

    def rs_at(a, i):
        if i < 252 or any(a[j] is None for j in (i, i - 63, i - 126, i - 189, i - 252)):
            return None
        return 0.4 * (a[i] / a[i - 63] - 1) + 0.2 * (a[i] / a[i - 126] - 1) + 0.2 * (a[i] / a[i - 189] - 1) + 0.2 * (a[i] / a[i - 252] - 1)

    def mm_at(i):
        s50, s150, s200, s200m = sm(i, 50), sm(i, 150), sm(i, 200), sm(i - 21, 200)
        r, rp = rs_at(c, i), rs_at(sp, i)
        if s200m is None or r is None or rp is None:
            return None
        y = c[max(0, i - 251):i + 1]
        x = c[i]
        return sum([x > s150 and x > s200, s150 > s200, s200 > s200m, s50 > s150 and s50 > s200, x > s50,
                    x >= min(y) * 1.3, x >= max(y) * 0.75, r > rp])

    st, ep, ed, last_exit, why = "flat", None, None, None, ""
    start = None
    for i in range(253, n):
        m = mm_at(i)
        if m is None:
            continue
        start = start or dates[i]
        if st == "flat":
            if m >= LF_IN_MM and c[i] > max(c[i - LF_BREAK:i]):
                st, ep, ed, why = "long", c[i], dates[i], f"Minervini {m}/8 und Schluss über dem 20-Tage-Hoch"
        else:
            out = f"Minervini nur noch {m}/8" if m < LF_OUT_MM else \
                "Schluss mehr als 10 % unter dem Einstieg" if c[i] < ep * (1 - LF_STOP) else None
            if out:
                last_exit = {"d": dates[i], "px": round(c[i], 4), "pct": round((c[i] / ep - 1) * 100, 1), "why": out,
                             "in": ed}
                st, ep, ed, why = "flat", None, None, out
    if start is None:
        return None
    m = mm_at(n - 1)
    res = {"st": st, "mm": m, "start": start}
    if st == "long":
        res.update(since=ed, ep=round(ep, 4), pct=round((c[-1] / ep - 1) * 100, 1), why=why,
                   stop=round(ep * (1 - LF_STOP), 4))
    if last_exit:
        res["exit"] = last_exit
    return res


WY_RANGE = 40   # Handelstage für die Handelsspanne (ca. 2 Monate)


def wyckoff(c, v):
    """Vereinfachte, regelbasierte Wyckoff-Einordnung aus Schlusskursen und Volumen.
    Handelsspanne = Tage -40 bis -6, die letzten 5 Tage prüfen Ausbruch, Spring und Upthrust."""
    R = WY_RANGE
    if len(c) < R + 120 or len(v) != len(c):
        return None
    last = c[-1]
    s50, s200, s200m = sma(c, 50), sma(c, 200), sma(c[:-21], 200)
    base = c[-R:-5]
    bh, bl = max(base), min(base)
    width = bh / bl - 1
    before = c[-R] / c[-R - 80] - 1                     # Bewegung in den ~4 Monaten vor der Spanne
    up = sum(v[i] for i in range(len(c) - R, len(c)) if c[i] > c[i - 1] and v[i])
    dn = sum(v[i] for i in range(len(c) - R, len(c)) if c[i] < c[i - 1] and v[i])
    ud = round(up / dn, 2) if dn else None             # Volumen an Plus-Tagen / Minus-Tagen
    va = [x for x in v[-51:-1] if x]
    vavg = sum(va) / len(va) if va else 0
    rv = lambda i: (v[i] / vavg) if vavg and v[i] else 0  # noqa: E731
    last5 = range(len(c) - 5, len(c))
    hi52 = max(c[-252:])
    in_range = width <= 0.25 and abs(last / c[-R] - 1) <= 0.12
    ev, evs = None, 0
    if last > bh and any(c[i] > bh and c[i] > c[i - 1] and rv(i) >= 1.5 for i in last5):
        ev, evs = "Ausbruch über die Spanne mit hohem Volumen (Sign of Strength)", 2
    elif min(c[i] for i in last5) < bl and last > bl:
        low_vol = all(rv(i) < 1.2 for i in last5 if c[i] < bl)
        ev, evs = "Spring: kurz unter die Spanne gefallen und zurückgekehrt" + (" – bei wenig Volumen (gutes Zeichen)" if low_vol else ""), 2 if low_vol else 1
    elif max(c[i] for i in last5) > bh and last < bh:
        ev, evs = "Upthrust: kurz über die Spanne gestiegen und zurückgefallen", -1
    elif last < bl and any(c[i] < bl and c[i] < c[i - 1] and rv(i) >= 1.5 for i in last5):
        ev, evs = "Bruch unter die Spanne mit hohem Volumen (Sign of Weakness)", -2
    dem = ud is not None and ud >= 1.15
    sup = ud is not None and ud <= 0.85
    if in_range:
        if before <= -0.15 or last < s200:
            ph, sc = ("Akkumulation – Bodenbildung, Nachfrage nimmt zu", 1) if dem else \
                     ("Re-Distribution – Pause im Abwärtstrend, Angebot überwiegt", -2) if sup else \
                     ("Bodenbildung möglich – Volumen noch unentschieden", 0)
        elif before >= 0.15:
            ph, sc = ("Re-Akkumulation – Pause im Aufwärtstrend", 1) if dem else \
                     ("Distribution möglich – Topbildung, Angebot überwiegt", -2) if sup else \
                     ("Seitwärts nach Anstieg – Richtung offen", 0)
        else:
            ph, sc = "Seitwärts-Range ohne klaren Vortrend", 0
    elif last > s50 > s200 and s200 > s200m:
        ph, sc = ("Markup – Aufwärtsphase" + (" nahe Hoch" if last >= hi52 * 0.95 else ""), 2)
    elif last < s50 < s200:
        ph, sc = "Markdown – Abwärtsphase", -2
    elif last < s50 and last < s200:
        ph, sc = "Schwächephase – Kurs unter SMA 50 und 200", -1
    else:
        ph, sc = "Übergang – kein eindeutiger Trend", 0
    sc = max(-2, min(2, sc + evs))
    conf = "mittel" if (ev and evs * (1 if dem else -1 if sup else 0) > 0) or (sc > 0 and dem) or (sc < 0 and sup) else "niedrig"
    return {"ph": ph, "ev": ev, "sc": sc, "conf": conf, "ud": ud, "bh": round(bh, 4), "bl": round(bl, 4),
            "w": round(width * 100, 1), "pre": round(before * 100, 1), "rng": in_range}


def fmt(x, nd=2):
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


MARKET = [("^NDX", "Nasdaq 100"), ("^GSPC", "S&P 500"), ("^GDAXI", "DAX"), ("^VIX", "VIX")]
MARKET_CHART = {"^NDX": "INDEX_NDX", "^GSPC": "INDEX_GSPC", "^GDAXI": "INDEX_GDAXI", "^VIX": "INDEX_VIX"}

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
    # Ein tiefer Abwärtstrend ist ein Zustand, kein frisches Ereignis: er steht unter „Warnung“ (unten),
    # damit „Dringend“ nur das meldet, was sich heute geändert hat.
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
        why["warn"].append(f"Abwärtstrend, {fmt(abs(dd), 0)} % unter 52W-Hoch" if dd <= -35 else "Unter SMA 200 im Abwärtstrend")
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

    # Ereignisse für den Technik-Baustein im Gesamtscore (ohne Termine wie Quartalszahlen)
    ev = [k for k, on in (("br200", br200), ("death", death), ("crash", bool(s50 and last < s50 and chg <= -7)),
                          ("br50", br50 and not br200), ("golden", golden),
                          ("high", bool(up and last >= hi * (1 - SETUP_NEAR_HIGH))), ("ob", r is not None and r >= 78)) if on]
    lvl = next((k for k in LEVELS[:-1] if why[k]), "hold")
    reasons = [w for k in LEVELS[:-1] for w in why[k]]
    if lvl == "hold":
        reasons = ["Aufwärtstrend intakt" if up else "Abwärtstrend" if down else
                   "Kurs unter SMA 50 und 200 – Trend angeschlagen" if s50 and s200 and last < s50 and last < s200 else
                   "Seitwärts / kein klares Signal"]
        ideas = ["Halten bzw. abwarten"]
    return {
        "lvl": lvl, "label": LABELS[lvl], "why": reasons, "idea": ideas[0] if ideas else "",
        "stop": round(stop, 4) if stop else None,
        "rsi": round(r, 1) if r is not None else None,
        "p20": round(p20, 2) if p20 is not None else None,
        "dd": round(dd, 2), "trend": "auf" if up else "ab" if down else "seitwärts",
        "ev": ev,
    }


def yahoo_history(symbol, rng="2y", interval="1d", with_volume=False):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbol) + f"?range={rng}&interval={interval}")
    j = get_json(url)
    res = j["chart"]["result"][0]
    ts = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    closes = q.get("close") or []
    vols = q.get("volume") or [None] * len(closes)
    meta = res.get("meta", {})
    div = 100.0 if meta.get("currency") in ("GBp", "GBX", "ZAc", "ILA") else 1.0  # Pence -> Pfund
    rows = [(datetime.fromtimestamp(t, timezone.utc).date(), c / div) + ((int(v or 0),) if with_volume else ())
            for t, c, v in zip(ts, closes, vols) if c is not None]
    if div != 1.0:
        meta = dict(meta, currency={"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}[meta["currency"]])
    if len(rows) < 2:
        raise ValueError("zu wenige Kursdaten")
    return rows, meta


VOL_HIGH = 2.0   # Handelsvolumen ab 2x des 50-Tage-Schnitts gilt als ungewöhnlich


def volume_info(vrows):
    """Tagesvolumen im Vergleich zum Schnitt der 50 Handelstage davor (RVOL)."""
    vols = [r[2] for r in vrows]
    base = [v for v in vols[-51:-1] if v]
    if not vols or not vols[-1] or len(base) < 20:
        return None
    avg = sum(base) / len(base)
    last5 = [v for v in vols[-5:] if v]
    return {"v": vols[-1], "avg": int(avg), "rvol": round(vols[-1] / avg, 2),
            "rvol5": round(sum(last5) / len(last5) / avg, 2) if last5 else None}


def volume_note(vi, chg):
    """Kurze Einordnung für die Begründung, oder None."""
    if not vi or vi["rvol"] < VOL_HIGH:
        return None
    x = fmt(vi["rvol"], 1)
    if chg >= 1:
        return f"Handelsvolumen {x}× über dem Schnitt bei Kursplus – starkes Kaufinteresse"
    if chg <= -1:
        return f"Handelsvolumen {x}× über dem Schnitt bei Kursminus – starker Verkaufsdruck"
    return f"Handelsvolumen {x}× über dem Schnitt – ungewöhnlich viel Bewegung"


def chart_file(tk):
    return os.path.join(CHARTS, "".join(ch if ch.isalnum() else "_" for ch in tk) + ".json")


def fill_missing_days(tk, vrows):
    """Handelstage ergänzen, die Yahoo gerade nicht liefert, die wir aber schon gespeichert haben.

    Nachts fehlt bei Yahoo teils der letzte US-Handelstag; ohne Ergänzung würden neuere Kurse durch ältere
    ersetzt und falsche Signale entstehen. Quelle ist die Chartdatei des letzten Tageslaufs. Nur die letzten
    10 Kalendertage vor heute und nur, wenn der Tag davor zum gespeicherten Kurs passt (sonst z. B. Split)."""
    try:
        with open(chart_file(tk), encoding="utf-8") as f:
            stored = json.load(f)["d"]
    except Exception:  # noqa: BLE001
        return vrows
    today = datetime.now(timezone.utc).date()
    have = {r[0]: r for r in vrows}
    known = {date.fromisoformat(d): (c, v) for d, c, v in stored}
    added = []
    for d in sorted(known):
        if d in have or not today - timedelta(days=10) <= d < today:
            continue
        before = max((x for x in have if x < d), default=None)
        if before not in known or abs(have[before][1] / known[before][0] - 1) > 0.005:
            continue
        have[d] = (d, known[d][0], int(known[d][1] or 0))
        added.append(d.isoformat())
    if added:
        print(f"    ~ {tk}: bei Yahoo fehlende Tage aus eigenem Bestand ergänzt: {', '.join(added)}")
    return [have[d] for d in sorted(have)]


def write_chart(tk, symbol, daily, cur):
    """Chartdaten für die Webseite: 2 Jahre täglich (aus daily) + 5 Jahre wöchentlich."""
    try:
        weekly, _ = yahoo_history(symbol, "5y", "1wk", with_volume=True)
    except Exception as e:  # noqa: BLE001
        print(f"    ! Wochendaten {tk}: {e}")
        weekly = []
    out = {"tk": tk, "cur": cur,
           "d": [[d.isoformat(), round(c, 4), v] for d, c, v in daily],
           "w": [[d.isoformat(), round(c, 4), v] for d, c, v in weekly]}
    with open(chart_file(tk), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))


def _pick(m, *keys):
    for k in keys:
        v = m.get(k)
        if isinstance(v, (int, float)):
            return float(v)
    return None


VAL_LABELS = {"teuer": "🔴 Teuer / überbewertet", "ambitioniert": "🟠 Ambitioniert bewertet",
              "fair": "🟢 Fair bewertet", "guenstig": "🟢 Günstig bewertet"}


def finnhub_valuation(key, sym, debug=False):
    """Bewertung aus Finnhub-Kennzahlen (KGV, KUV, Wachstum) und den letzten Quartalszahlen.
    Regelbasiert, keine Anlageberatung."""
    base = "https://finnhub.io/api/v1/"
    m = get_json(base + "stock/metric?" + urllib.parse.urlencode({"symbol": sym, "metric": "all", "token": key})).get("metric") or {}
    time.sleep(1.05)
    try:
        earn = get_json(base + "stock/earnings?" + urllib.parse.urlencode({"symbol": sym, "token": key})) or []
    except Exception:  # noqa: BLE001
        earn = []
    time.sleep(1.05)
    if debug:
        print("    Finnhub-Kennzahlen (Auszug):", {k: m[k] for k in sorted(m) if any(x in k.lower() for x in ("pe", "ps", "growth"))})
    if not m:
        return None
    pe = _pick(m, "peTTM", "peExclExtraTTM", "peBasicExclExtraTTM", "peNormalizedAnnual")
    ps = _pick(m, "psTTM", "psAnnual")
    rev_g = _pick(m, "revenueGrowthTTMYoy", "revenueGrowthQuarterlyYoy", "revenueGrowth3Y")
    eps_g = _pick(m, "epsGrowthTTMYoy", "epsGrowthQuarterlyYoy", "epsGrowth3Y", "epsGrowth5Y")
    peg = _pick(m, "pegTTM", "pegRatio")
    if peg is None and pe and pe > 0 and eps_g and eps_g > 0:
        peg = pe / eps_g
    grow = max([g for g in (rev_g, eps_g) if g is not None], default=None)
    why, lvl = [], None
    # 🔴 teuer
    if pe and pe > 0 and peg and peg > 3 and eps_g and eps_g > 0:
        why.append(f"PEG {fmt(peg, 2 if peg < 1 else 1)}: KGV {fmt(pe, 0)} deutlich über dem Gewinnwachstum ({fmt(eps_g, 0)} %)")
    if pe and pe > 60 and (rev_g is None or rev_g < 25):
        why.append(f"KGV {fmt(pe, 0)} bei nur {fmt(rev_g or 0, 0)} % Umsatzwachstum")
    if (pe is None or pe <= 0) and ps and ps > 10:
        why.append(f"Verlust und Kurs-Umsatz-Verhältnis {fmt(ps, 1)}")
    if ps and ps > 20 and (rev_g is None or rev_g < 40):
        why.append(f"Kurs-Umsatz-Verhältnis {fmt(ps, 1)} sehr hoch")
    if pe and pe > 40 and eps_g is not None and eps_g < 0:
        why.append(f"KGV {fmt(pe, 0)} bei schrumpfendem Gewinn ({fmt(eps_g, 0)} %)")
    if why:
        lvl = "teuer"
    else:
        if pe and pe > 0 and peg and 2 <= peg <= 3:
            why.append(f"PEG {fmt(peg, 2 if peg < 1 else 1)}: Wachstum ist eingepreist")
        if pe and 35 <= pe <= 60 and (grow is None or grow < 15):
            why.append(f"KGV {fmt(pe, 0)} bei mäßigem Wachstum")
        if ps and 8 <= ps <= 20 and (rev_g is None or rev_g < 20):
            why.append(f"Kurs-Umsatz-Verhältnis {fmt(ps, 1)}")
        if ps and ps > 20:
            why.append(f"Kurs-Umsatz-Verhältnis {fmt(ps, 1)} – nur durch sehr hohes Wachstum ({fmt(rev_g or 0, 0)} %) gedeckt")
        if pe and pe > 25 and eps_g is not None and eps_g < 0:
            why.append(f"KGV {fmt(pe, 0)} bei schrumpfendem Gewinn ({fmt(eps_g, 0)} %)")
        if not why and pe and pe >= 25 and not (peg is not None and 0 < peg < 1.5):
            why.append(f"KGV {fmt(pe, 0)}" + (f", PEG {fmt(peg, 2 if peg < 1 else 1)}" if peg else "") + " – Wachstum muss weiter liefern")
        if why:
            lvl = "ambitioniert"
        elif pe and pe > 0:
            if pe < 15 and (peg is None or peg < 1) and (grow is None or grow > 0):
                lvl = "guenstig"
                why.append(f"KGV {fmt(pe, 0)}" + (f", PEG {fmt(peg, 2 if peg < 1 else 1)}" if peg else ""))
            elif (peg is not None and 0 < peg < 1.5) or pe < 25:
                lvl = "fair"
                why.append(f"KGV {fmt(pe, 0)}" + (f", PEG {fmt(peg, 2 if peg < 1 else 1)}" if peg else "") + (f", Wachstum {fmt(grow, 0)} %" if grow is not None else ""))
    if not lvl and (pe is None or pe <= 0):
        why.append("Verlust – KGV nicht aussagekräftig" + (f", Kurs-Umsatz-Verhältnis {fmt(ps, 1)}" if ps else ""))
    # Letzte Quartalszahlen: über oder unter der Erwartung?
    last = None
    q = [e for e in earn if isinstance(e.get("actual"), (int, float)) and isinstance(e.get("estimate"), (int, float))][:4]
    if q:
        e = q[0]
        sp = e.get("surprisePercent")
        if not isinstance(sp, (int, float)):
            sp = (e["actual"] / e["estimate"] - 1) * 100 if e["estimate"] else 0
        beats = sum(x["actual"] >= x["estimate"] for x in q)
        last = {"period": e.get("period"), "actual": e["actual"], "estimate": e["estimate"],
                "surprise": round(sp, 1), "beats": beats, "of": len(q)}
        if e["actual"] < e["estimate"]:
            pd = e.get("period") or ""
            why.append(f"Letzte Zahlen{(' (Quartal ' + pd[5:7] + '/' + pd[:4] + ')') if len(pd) >= 7 else ''} unter Erwartung ({fmt(sp, 1)} %)")
        else:
            why.append(f"Letzte Zahlen über Erwartung (+{fmt(abs(sp), 1)} %), {beats} von {len(q)} Quartalen übertroffen")
    r1 = lambda x: round(x, 2) if x is not None else None  # noqa: E731
    fund = {"mc": r1(_pick(m, "marketCapitalization")),           # Mio. in Handelswährung
            "gm": r1(_pick(m, "grossMarginTTM", "grossMarginAnnual")),
            "nm": r1(_pick(m, "netProfitMarginTTM", "netProfitMarginAnnual")),
            "om": r1(_pick(m, "operatingMarginTTM", "operatingMarginAnnual")),
            "dy": r1(_pick(m, "dividendYieldIndicatedAnnual", "currentDividendYieldTTM")),
            "beta": r1(_pick(m, "beta")),
            "revQ": r1(_pick(m, "revenueGrowthQuarterlyYoy")),
            "epsQ": r1(_pick(m, "epsGrowthQuarterlyYoy")),
            "debtEq": r1(_pick(m, "totalDebt/totalEquityQuarterly", "totalDebt/totalEquityAnnual")),
            "cur": r1(_pick(m, "currentRatioQuarterly", "currentRatioAnnual"))}
    if not lvl and not last and not why and not any(v is not None for v in fund.values()):
        return None
    return {"fund": fund, "lvl": lvl, "label": VAL_LABELS.get(lvl, "⚪ Bewertung: keine klare Einstufung"), "why": why,
            "pe": round(pe, 1) if pe else None, "ps": round(ps, 1) if ps else None,
            "peg": round(peg, 2) if peg else None, "revG": round(rev_g, 1) if rev_g is not None else None,
            "epsG": round(eps_g, 1) if eps_g is not None else None, "last": last,
            "asOf": date.today().isoformat()}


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
    earnings = {}
    for k in range(4):   # in 4 Blöcken à 25 Tage (große Zeiträume liefert Finnhub evtl. unvollständig)
        for sym, d in finnhub_earnings(key, today + timedelta(days=25 * k), today + timedelta(days=25 * k + 24)).items():
            if sym not in earnings or d < earnings[sym]:
                earnings[sym] = d
    print(f"Finnhub: {'Key gesetzt' if key else 'kein Key'}, {len(earnings)} Earnings-Termine in 100 Tagen")

    old_stocks, old_spx, old_market = {}, None, {}
    try:
        with open(os.path.join(DATA, "prices.json"), encoding="utf-8") as f:
            old_all = json.load(f)
        old_stocks, old_spx = old_all.get("stocks", {}), old_all.get("spxRs")
        old_market = old_all.get("market", {})
    except Exception:  # noqa: BLE001
        pass

    os.makedirs(CHARTS, exist_ok=True)
    market, spx_rs, spx_map = {}, None, {}
    for sym, label in MARKET:
        try:
            rows, meta = yahoo_history(sym, with_volume=True)
            rows = fill_missing_days(MARKET_CHART[sym], rows)
            if rows[-1][0].isoformat() < (old_market.get(label) or {}).get("asOf", ""):
                raise ValueError(f"Yahoo liefert nur Daten bis {rows[-1][0]}")
            c = [r[1] for r in rows]
            if sym == "^GSPC":  # Vergleichsmaßstab für die relative Stärke (Minervini)
                spx_rs = rs_raw(c)
                spx_map = {r[0].isoformat(): r[1] for r in rows}
            if not INTRADAY:   # Nasdaq: Vergleichslinie im Chart; alle: eigener Bestand für fehlende Tage
                write_chart(MARKET_CHART[sym], sym, rows, meta.get("currency"))
            market[label] = {"price": round(c[-1], 2), "chg": round((c[-1] / c[-2] - 1) * 100, 2),
                             "asOf": rows[-1][0].isoformat()}
            rows = [r[:2] for r in rows]
            print(f"  ✓ Markt {label}: {c[-1]:.2f}")
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ Markt {label}: {e}")
            if old_market.get(label):       # letzten Stand behalten
                market[label] = old_market[label]

    if spx_rs is None:
        spx_rs = old_spx                    # S&P 500 nicht geladen: letzten Vergleichswert nehmen
    prices, signals, failed, actions = {}, [], [], []

    def keep_old(item):
        """Letzten Stand samt Handlungshinweis übernehmen."""
        tk = item["tk"]
        o = prices[tk] = old_stocks[tk]
        oa = o.get("action") or {}
        if oa.get("lvl", "hold") != "hold":
            actions.append({"tk": tk, "name": item.get("name", tk),
                            **{k: oa.get(k) for k in ("lvl", "label", "why", "idea", "stop", "new")},
                            "val": (o.get("val") or {}).get("lvl"), "rvol": (o.get("vol") or {}).get("rvol")})

    for item in wl:
        tk, ysym = item["tk"], item.get("yahoo", item["tk"])
        try:
            vrows, meta = yahoo_history(ysym, with_volume=True)
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ {tk} ({ysym}): {e}")
            failed.append(tk)
            if old_stocks.get(tk):          # letzten Stand behalten statt die Aktie von der Seite zu nehmen
                keep_old(item)
            continue
        vrows = fill_missing_days(tk, vrows)
        o = old_stocks.get(tk) or {}
        if vrows[-1][0].isoformat() < o.get("asOf", ""):   # nie neuere Kurse durch ältere ersetzen
            print(f"  ~ {tk}: Yahoo liefert nur Daten bis {vrows[-1][0]}, Stand {o['asOf']} bleibt")
            keep_old(item)
            continue
        if not INTRADAY:
            try:
                write_chart(tk, ysym, vrows, meta.get("currency"))
            except Exception as e:  # noqa: BLE001
                print(f"    ! Chartdatei {tk}: {e}")
        rows = [r[:2] for r in vrows][-252:]   # Kennzahlen auf Basis von 1 Jahr (52 Wochen, reicht für SMA 200)
        closes = [c for _, c in rows]
        last, prev = closes[-1], closes[-2]
        s50, s200 = sma(closes, 50), sma(closes, 200)
        p50, p200 = sma(closes[:-1], 50), sma(closes[:-1], 200)
        hi, lo = max(closes), min(closes)
        chg = (last / prev - 1) * 100
        earn = earnings.get(item.get("finnhub", tk))
        earn_days = (date.fromisoformat(earn) - today).days if earn else None
        act = assess(closes, earn_days)
        full_c, full_v = [r[1] for r in vrows], [r[2] for r in vrows]
        mm = minervini(full_c, spx_rs)
        # Trendfolge-Signal nur aus abgeschlossenen Handelstagen (im laufenden Handel ohne den heutigen Teil-Tag)
        lf_rows = vrows[:-1] if INTRADAY and vrows[-1][0] >= datetime.now(timezone.utc).date() else vrows
        try:
            lf = trend_signal([r[0].isoformat() for r in lf_rows], [r[1] for r in lf_rows], spx_map) if spx_map else None
        except Exception as e:  # noqa: BLE001
            print(f"    ! Trendfolge-Signal {tk}: {e}")
            lf = None
        if lf is None and (old_stocks.get(tk) or {}).get("lf"):
            lf = old_stocks[tk]["lf"]
        wyk = wyckoff(full_c, full_v)
        vi = volume_info(vrows)
        vnote = volume_note(vi, chg)
        if vnote:
            if act["lvl"] == "hold":
                act.update(lvl="watch", label=LABELS["watch"], why=[vnote],
                           idea="Nachrichtenlage prüfen – hohes Volumen kündigt oft größere Bewegungen an")
            else:
                act["why"].append(vnote)
        val = None
        if INTRADAY:
            val = (old_stocks.get(tk) or {}).get("val")
        elif key:
            try:
                val = finnhub_valuation(key, item.get("finnhub", tk), debug=not prices)
            except Exception as e:  # noqa: BLE001
                print(f"    ! Bewertung {tk}: {e}")
        if val and val["lvl"] == "teuer":
            if act["lvl"] == "buy":
                act["why"].append("Achtung: hoch bewertet – Rückschlagrisiko größer")
            elif act["lvl"] in ("danger", "warn"):
                act["why"].append("Dazu: hoch bewertet")
        # "neu" = Stufe anders als am vorherigen Handelstag (Wiederholungslauf am selben Tag behält den Vergleich)
        oa = o.get("action") or {}
        prev_lvl = oa.get("prevLvl") if o.get("asOf") == rows[-1][0].isoformat() else oa.get("lvl")
        act["prevLvl"] = prev_lvl
        # Herabstufung von „Dringend“ auf „Warnung“ ist keine Neuigkeit (sonst meldet Telegram alte Abwärtstrends neu)
        act["new"] = prev_lvl != act["lvl"] and not (prev_lvl == "danger" and act["lvl"] == "warn")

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
            "val": val,
            "vol": vi,
            "mm": mm,
            "wyk": wyk,
            "lf": lf,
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
        if vnote:
            signals.append({"tk": tk, "name": name, "type": "volumen", "text": vnote})
        if act["lvl"] != "hold":
            actions.append({"tk": tk, "name": name, **{k: act[k] for k in ("lvl", "label", "why", "idea", "stop", "new")},
                            "val": val["lvl"] if val else None, "rvol": vi["rvol"] if vi else None})
        time.sleep(0.3)

    # Rang der relativen Stärke innerhalb der Watchlist (0–99, wie das IBD-RS-Rating, nur kleinere Vergleichsgruppe)
    rsl = sorted(p["mm"]["rs"] for p in prices.values() if p.get("mm") and p["mm"].get("rs") is not None)
    for p in prices.values():
        m = p.get("mm")
        if m and m.get("rs") is not None and len(rsl) > 1:
            m["rsRank"] = round(99 * sum(x < m["rs"] for x in rsl) / (len(rsl) - 1))

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "prices.json"), "w", encoding="utf-8") as f:
        json.dump({"updated": now, "source": "Yahoo Finance", "intraday": INTRADAY, "market": market, "spxRs": spx_rs,
                   "stocks": prices}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA, "signals.json"), "w", encoding="utf-8") as f:
        order = {k: i for i, k in enumerate(LEVELS)}
        actions.sort(key=lambda a: order[a["lvl"]])
        json.dump({"updated": now, "count": len(signals), "signals": signals, "actions": actions,
                   "note": "Regelbasierte Signale aus Kursdaten, keine Anlageberatung.", "failed": failed},
                  f, ensure_ascii=False, indent=1)

    print(f"\nFertig: {len(prices)} Kurse von Yahoo, {len(failed)} Fehler {failed or ''}, {len(signals)} Signale, "
          + ", ".join(f"{sum(a['lvl'] == k for a in actions)} {k}" for k in LEVELS[:-1]))
    if wl and len(failed) >= len(wl):
        sys.exit("Keine Kurse geladen – Abbruch.")


if __name__ == "__main__":
    main()
