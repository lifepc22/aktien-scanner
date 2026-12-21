#!/usr/bin/env python3
"""Aktien-Scanner: Gesamtscore 0–100 je Aktie aus allen Datenquellen.

Acht Bausteine (je 0–100, 50 = neutral), fehlende Bausteine werden weggelassen und die Gewichte neu verteilt:
  Technik 25 %        Minervini-Trendvorlage, relative Stärke, Wyckoff, Tagesereignisse, 20-Tage-Momentum, Volumen
  Fundamental 20 %    Bewertung (KGV/PEG-Regel), SEC-Zahlen: Wachstum, Free-Cashflow-Marge, Netto-Cash, Rückkäufe
  Analysten 15 %      Empfehlungen und Hoch-/Herabstufungen (gegen den üblichen Optimismus normiert), Kursziel-Abstand
  Branche 10 %        Geldfluss in Branche und Sektor der Aktie (data/sectors.json, Sektor-/Branchen-ETFs vs. S&P 500)
  Insider/Politik 10 % Insider-Käufe/-Verkäufe (90 T.), Käufe/Verkäufe von US-Abgeordneten (90 T.)
  Stimmung 10 %       Einordnung der News (7 T.), Alpha-Vantage-Stimmung, Reddit-Aufmerksamkeit
  Positionierung 5 %  Leerverkaufsquote, Put/Call-Verhältnis
  Marktumfeld 5 %     Marktampel (gleich für alle Aktien, unterscheidet also nicht zwischen ihnen)
Dazu je Aktie:
  bo   Ausbruchs-Check: Ausbruchsmarke (höchster Schluss der ~3 Monate vor der letzten Woche), Abstand,
       enge Kursspanne und ruhiges Volumen vor dem Ausbruch (Minervini-/O'Neil-Idee)
  hot  Chancen-Rang aus Gesamtscore, Ausbruchs-Check, Branchen-Geldfluss und Warnsignalen
       → 3 = sehr interessant, 2 = interessant, 1 = beobachten, 0 = nichts Besonderes
Ergebnis: data/score.json {updated, weights, stocks: {tk: {t, lbl, parts, why, cov, bo, hot}}, top: [...], hist: {tk: {datum: t}}}
Regelbasiert und erklärbar – keine Anlageberatung.
"""
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "score.json")
W = {"tech": 25, "fund": 20, "ana": 15, "sect": 10, "ins": 10, "sent": 10, "pos": 5, "mkt": 5}
NAMES = {"tech": "Technik", "fund": "Fundamental", "ana": "Analysten", "sect": "Branchen-Geldfluss",
         "ins": "Insider & Politik", "sent": "Stimmung", "pos": "Positionierung", "mkt": "Marktumfeld"}


def load(n, d):
    try:
        with open(os.path.join(DATA, n), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return d


def clamp(x):
    return max(0, min(100, round(x)))


def label(t):
    return "stark" if t >= 70 else "positiv" if t >= 57 else "neutral" if t >= 43 else "schwach" if t >= 30 else "sehr schwach"


EV = {"br200": -8, "death": -6, "crash": -6, "br50": -4, "golden": 4, "high": 4, "ob": -4}
EV_TXT = {"br200": "unter SMA 200 gefallen", "death": "Death Cross", "crash": "Kurssturz", "br50": "unter SMA 50 gefallen",
          "golden": "Golden Cross", "high": "nahe 52W-Hoch", "ob": "überkauft"}


def tech(p, why):
    """Technik aus Bausteinen um 50 herum: Trendstruktur (Minervini), relative Stärke, Wyckoff,
    Ereignisse des Tages, Schwung und Volumen. Termine (Quartalszahlen) zählen hier bewusst nicht."""
    a = p.get("action") or {}
    px, s50, s200 = p.get("price"), p.get("sma50"), p.get("sma200")
    if not a.get("lvl") or not px:
        return None
    s, txt = 50.0, []
    mm = p.get("mm") or {}
    if mm.get("of"):                                   # Trend Template: 8/8 → +15, 0/8 → −15
        s += (mm["n"] / mm["of"] - 0.5) * 30
        txt.append(f"Minervini {mm['n']}/{mm['of']}")
    elif s50 and s200:
        s += 12 if px > s50 > s200 else 5 if px > s200 else -5 if px > s50 else -12
    if mm.get("rsRank") is not None:                   # relative Stärke in der Watchlist: ±10
        s += (mm["rsRank"] - 50) * 0.2
        txt.append(f"rel. Stärke {mm['rsRank']}/99")
    elif mm.get("rs") is not None and mm.get("spxRs") is not None:
        s += max(-10, min(10, (mm["rs"] - mm["spxRs"]) / 3))
    wy = p.get("wyk") or {}
    if wy.get("sc") is not None:                       # Wyckoff-Phase: ±6
        s += 3 * wy["sc"]
    ev = a.get("ev")
    if ev is None:                                     # ältere Daten ohne Ereignisliste: Signal-Stufe als Ersatz
        s += {"buy": 4, "watch": 2, "hold": 0, "warn": -3, "danger": -8}.get(a.get("lvl"), 0)
        ev = []
    s += max(-12, min(8, sum(EV.get(e, 0) for e in ev)))
    txt += [EV_TXT[e] for e in ev if e in EV_TXT]
    p20 = a.get("p20")
    if p20 is not None:                                # Schwung 20 Tage: ±5
        s += max(-5, min(5, p20 / 4))
    rv = (p.get("vol") or {}).get("rvol")
    if rv and rv >= 2:
        s += 4 if (p.get("chg") or 0) > 0 else -4
    rsi = a.get("rsi")
    why.append("Technik: " + (", ".join(txt[:3]) or "Trend") + (f", RSI {round(rsi)}" if rsi is not None else ""))
    return clamp(s)


def fund(p, sec, why):
    v = p.get("val") or {}
    parts = []
    lv = {"guenstig": 72, "fair": 62, "ambitioniert": 45, "teuer": 30}.get(v.get("lvl"))
    if lv is not None:
        parts.append(lv)
        why.append(f"Bewertung: {v.get('lvl')}")
    eq = (v.get("fund") or {}).get("epsQ")
    if eq is not None:                                 # Gewinnwachstum je Aktie zum Vorjahresquartal
        parts.append(50 + max(-20, min(20, eq / 2)))
    last = v.get("last") or {}
    if last.get("of"):
        parts.append(40 + 20 * last.get("beats", 0) / last["of"])
    if sec and (sec.get("revYoY") is not None or sec.get("fcfM") is not None):
        s = 50
        g = sec.get("revYoY")
        if g is not None:
            s += max(-15, min(18, g / 2))
            if sec.get("revYoYPrev") is not None:
                s += 4 if g > sec["revYoYPrev"] + 3 else -4 if g < sec["revYoYPrev"] - 3 else 0
        fm = sec.get("fcfM")
        if fm is not None:
            s += max(-12, min(12, fm / 2.5))
        nc = sec.get("netCash")
        if nc is not None and sec.get("revTTM"):
            s += max(-8, min(8, nc / sec["revTTM"] * 10))
        sh = sec.get("shYoY")
        if sh is not None:
            s += 4 if sh <= -1 else -5 if sh >= 3 else 0
        parts.append(clamp(s))
        why.append("SEC: Umsatz " + (f"{g:+.0f} %" if g is not None else "–") + (f", FCF-Marge {fm:.0f} %" if fm is not None else ""))
    return clamp(sum(parts) / len(parts)) if parts else None


REC_AVG = 0.8   # Analysten sind im Schnitt optimistisch: ca. +0,8 auf der Skala −2 … +2 ist „normal“
TGT_AVG = 12    # übliches Kursziel-Plus in %; erst was darüber liegt, ist ein echtes Plus


def rec_score(r):
    n = sum(r.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
    return (2 * r.get("strongBuy", 0) + r.get("buy", 0) - r.get("sell", 0) - 2 * r.get("strongSell", 0)) / n if n else None


def ana(p, x, why):
    parts, adj = [], 0
    r = x.get("rec")
    sc = rec_score(r) if r else None
    if sc is not None:
        parts.append(50 + (sc - REC_AVG) * 25)
        pv = rec_score(r.get("prev") or {})
        if pv is not None:                             # Hoch- oder Herabstufungen zum Vormonat: ±8
            adj = max(-8, min(8, (sc - pv) * 40))
            if abs(sc - pv) >= 0.1:
                why.append("Analysten stufen " + ("hoch" if sc > pv else "herab"))
    elif (x.get("yrec") or {}).get("mean"):
        parts.append(50 + (3 - x["yrec"]["mean"] - REC_AVG) * 25)   # Yahoo: 1 = stark kaufen … 5 = verkaufen
    t = x.get("tgt") or {}
    if t.get("a") and p.get("price"):
        up = (t["a"] / p["price"] - 1) * 100
        parts.append(50 + max(-25, min(25, up - TGT_AVG)))
        why.append(f"Kursziel {up:+.0f} %")
    return clamp(sum(parts) / len(parts) + adj) if parts else None


def insider(x, cg, why):
    i, s, has = x.get("ins"), 50, False
    if i:
        has = True
        if i.get("bP"):
            s += min(25, 10 + 5 * i["bP"])
            why.append(f"Insider kaufen ({i['bP']} Pers.)")
        elif i.get("sP", 0) >= 3 and i.get("sV", 0) > 5e7:
            s -= 8
    if cg:
        has = True
        net = cg.get("bN", 0) - cg.get("sN", 0)
        s += max(-10, min(15, net * 4))
        if cg.get("bN"):
            why.append(f"Abgeordnete: {cg['bN']} Käufe/{cg.get('sN', 0)} Verkäufe")
    return clamp(s) if has else None


def position(x, why):
    parts = []
    sh = x.get("short") or {}
    if sh.get("pf") is not None:
        parts.append(62 if sh["pf"] < 2 else 55 if sh["pf"] < 5 else 45 if sh["pf"] < 10 else 35 if sh["pf"] < 20 else 25)
        if sh["pf"] >= 10:
            why.append(f"Leerverkauf {sh['pf']:.0f} %")
    pc = x.get("pc") or {}
    v = pc.get("vol") if pc.get("vol") is not None else pc.get("oi")
    if v is not None:
        parts.append(clamp(50 + (0.9 - v) * 40))
    return clamp(sum(parts) / len(parts)) if parts else None


def sentiment(x, now, why):
    parts = []
    cut = (now - timedelta(days=7)).timestamp()
    w = sum((n.get("r") or 2) * (1 if n.get("s") == "p" else -1 if n.get("s") == "n" else 0)
            for n in x.get("news", []) if n.get("ts", 0) >= cut and n.get("de"))
    tot = sum((n.get("r") or 2) for n in x.get("news", []) if n.get("ts", 0) >= cut and n.get("de"))
    if tot:
        parts.append(50 + 35 * w / tot)
        if abs(w / tot) >= 0.3:
            why.append("News überwiegend " + ("positiv" if w > 0 else "negativ"))
    av = x.get("avs") or {}
    if av.get("n"):
        parts.append(50 + av["score"] * 80)
    rd = x.get("rd") or {}
    if rd.get("m", 0) >= 10 and rd["m"] >= 2 * max(rd.get("m24") or 0, 4):
        parts.append(58)
    return clamp(sum(parts) / len(parts)) if parts else None


def sector(tk, prof, SEC, why):
    """Geldfluss in Branche (60 %) und Sektor (40 %) der Aktie: Flusswert −100 … +100 → 10 … 90 Punkte."""
    items = {x["k"]: x for x in SEC.get("items", [])}
    e_ind = items.get((SEC.get("ind") or {}).get(tk))
    e_sec = items.get((SEC.get("sec") or {}).get((prof.get(tk) or {}).get("sec")) or (SEC.get("secTk") or {}).get(tk))
    if not e_ind and not e_sec:
        return None, None
    f = 0.6 * e_ind["score"] + 0.4 * e_sec["score"] if e_ind and e_sec else (e_ind or e_sec)["score"]
    main = e_ind or e_sec
    if abs(main["score"]) >= 12 or main.get("trend"):
        why.append(f"Branche {main['n']}: {main['lbl']}" + (f", {main['trend']}" if main.get("trend") else ""))
    info = {"k": main["k"], "n": main["n"], "s": main["score"], "lbl": main["lbl"], "tr": main.get("trend"), "q": main.get("q")}
    if e_ind and e_sec:
        info.update(sk=e_sec["k"], sn=e_sec["n"], ss=e_sec["score"])
    return clamp(50 + f * 0.4), info


def breakout(p):
    """Ausbruchs-Check aus den Tagesschlusskursen (prices.json → hist, ~6 Monate).
    Ausbruchsmarke = höchster Schluss der ~3 Monate vor den letzten 5 Tagen.
    st: "aus" = in den letzten 5 Tagen darüber geschlossen (frischer Ausbruch), "weit" = schon > 7 % darüber,
        "nah" = höchstens 8 % darunter, sonst None."""
    import math
    c = [h[1] for h in p.get("hist") or [] if h and h[1]]
    if len(c) < 75:
        return None
    last = c[-1]
    piv = max(c[-70:-5])
    lo = min(c[-70:])
    dist = (piv / last - 1) * 100                      # > 0: so viel % fehlen noch bis zur Marke
    r = [math.log(c[i] / c[i - 1]) for i in range(len(c) - 50, len(c))]
    sd = lambda a: (sum((x - sum(a) / len(a)) ** 2 for x in a) / (len(a) - 1)) ** 0.5  # noqa: E731
    tight = sd(r[-10:]) < 0.8 * sd(r)                  # Schwankung der letzten 2 Wochen deutlich kleiner
    rng10 = (max(c[-10:]) / min(c[-10:]) - 1) * 100
    vol = p.get("vol") or {}
    dry = vol.get("rvol5") is not None and vol["rvol5"] < 0.9
    st = None
    if last > piv:
        days = next((k for k in range(1, 6) if c[-k - 1] <= piv), None)
        st = "weit" if -dist > 7 else "aus" if days else "weit"
    elif dist <= 8:
        st = "nah"
    return {"st": st, "piv": round(piv, 4), "dist": round(dist, 2), "tight": tight, "rng10": round(rng10, 1),
            "dry": dry, "depth": round((piv / lo - 1) * 100, 1), "rv": vol.get("rvol"),
            "days": days if last > piv else None}


def de(x, nd=1):
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def hot(tk, z, p, bo, sinfo):
    """Chancen-Rang: Gesamtscore plus Zuschläge für ein sauberes Setup. Nur Aufwärtstrends kommen in Frage."""
    a = p.get("action") or {}
    mm = p.get("mm") or {}
    ratio = mm["n"] / mm["of"] if mm.get("of") else None
    s50, s200, px = p.get("sma50"), p.get("sma200"), p.get("price")
    trend_ok = (ratio is not None and ratio >= 0.75) or bool(px and s50 and s200 and px > s50 > s200)
    pts, tags = z["t"], []
    if bo and bo["st"] == "aus":
        pts += 6
        tags.append(("g", f"🚀 Ausbruch über {de(bo['piv'], 2)}" + (" mit Volumen" if (bo.get("rv") or 0) >= 1.4 else "")))
    elif bo and bo["st"] == "nah":
        pts += 5 if bo["dist"] <= 3 else 3 if bo["dist"] <= 5 else 1
        tags.append(("b", f"⏳ {de(bo['dist'])} % bis zur Ausbruchsmarke"))
        if bo["tight"]:
            pts += 2
            tags.append(("b", "🎯 enge Spanne"))
    elif bo and bo["st"] == "weit":
        tags.append(("a", "↗ schon weit gelaufen"))
    lf = p.get("lf") or {}
    if lf.get("st") == "long" and lf.get("since"):
        try:
            age = (datetime.now(timezone.utc).date() - datetime.fromisoformat(lf["since"]).date()).days
            if age <= 7:
                tags.append(("g", "🟢 neues Einstieg-Signal"))
        except ValueError:
            pass
    if ratio == 1:
        pts += 2
        tags.append(("g", "✅ Minervini 8/8"))
    elif ratio is not None and ratio >= 0.75:
        tags.append(("g", f"✅ Minervini {mm['n']}/{mm['of']}"))
    if sinfo:
        pts += max(-5, min(5, sinfo["s"] / 10))
        if sinfo["s"] >= 12:
            tags.append(("g", f"💸 {sinfo['n']} {sinfo['s']:+d} Zufluss"))
        elif sinfo["s"] <= -12:
            tags.append(("r", f"💸 {sinfo['n']} {sinfo['s']:+d} Abfluss"))
    lvl = a.get("lvl")
    ev = a.get("ev") or []
    if any(e in ev for e in ("br200", "death", "crash")):
        pts -= 10
    elif "br50" in ev:
        pts -= 4
    if "ob" in ev:
        pts -= 3
        tags.append(("a", "🔥 überkauft (RSI)"))
    earn = p.get("earn")
    if earn:
        try:
            d = (datetime.fromisoformat(earn).date() - datetime.now(timezone.utc).date()).days
            if 0 <= d <= 7:
                tags.append(("a", f"📅 Zahlen in {d} T." if d > 1 else "📅 Zahlen " + ("heute" if d == 0 else "morgen")))
        except ValueError:
            pass
    pts = round(pts, 1)
    good_setup = bool(bo and (bo["st"] == "aus" or (bo["st"] == "nah" and bo["dist"] <= 5)))
    if not trend_ok or lvl == "danger":
        h = 0
    elif pts >= 76 and z["t"] >= 63 and good_setup and (not sinfo or sinfo["s"] > -12):
        h = 3
    elif pts >= 71 and z["t"] >= 60:
        h = 2
    elif pts >= 66:
        h = 1
    else:
        h = 0
    return {"h": h, "pts": pts, "tags": tags[:5]}


def vola(hist):
    """Annualisierte Volatilität in % aus Tagesschlusskursen (wie im Technik-/Risiko-Reiter der Webseite)."""
    import math
    c = [h[1] for h in hist or [] if h and h[1]]
    if len(c) < 30:
        return None
    r = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
    m = sum(r) / len(r)
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))
    return sd * math.sqrt(252) * 100


RISK_W = {"vola": 35, "beta": 15, "dd": 15, "bil": 20, "val": 10, "earn": 5}


def risk(p, x, sec, now):
    """Risiko-Score 0 (sehr ruhig) … 100 (hochspekulativ), täglich aus aktuellen Daten.
    Schwankung (Volatilität, Beta), Abstand zum 52W-Hoch, Bilanz, Bewertung und nahe Quartalszahlen."""
    parts, info = {}, {}
    v = vola(p.get("hist"))
    if v is not None:
        parts["vola"] = clamp((v - 15) / 85 * 100)          # 15 % p.a. → 0, 100 % p.a. → 100
        info["vola"] = round(v)
    f = (p.get("val") or {}).get("fund") or {}
    yf = (x or {}).get("yfund") or {}
    beta = f.get("beta") if f.get("beta") is not None else yf.get("beta")
    if beta is not None:
        parts["beta"] = clamp((beta - 0.5) / 2.5 * 100)     # Beta 0,5 → 0, Beta 3 → 100
        info["beta"] = round(beta, 2)
    if p.get("hi52") and p.get("price"):
        dd = (p["price"] / p["hi52"] - 1) * 100
        parts["dd"] = clamp(-dd / 60 * 100)                 # am Hoch → 0, 60 % darunter → 100
        info["dd"] = round(dd, 1)
    nm = f.get("nm") if f.get("nm") is not None else yf.get("nm")
    de_ = f.get("debtEq") if f.get("debtEq") is not None else (yf["de"] / 100 if yf.get("de") is not None else None)
    nc = (sec or {}).get("netCash")
    if nm is not None or de_ is not None or nc is not None:
        b = 45
        if nm is not None:
            b += 35 if nm < 0 else 10 if nm < 5 else -15 if nm >= 15 else 0
        if nc is not None:
            b += -15 if nc > 0 else 10
        elif de_ is not None:
            b += 20 if de_ > 2 else 8 if de_ > 1 else -10 if de_ < 0.3 else 0
        parts["bil"] = clamp(b)
        info["bil"] = "Verlust" if nm is not None and nm < 0 else "Netto-Cash" if nc and nc > 0 else \
            "hoch verschuldet" if de_ is not None and de_ > 2 else "solide" if parts["bil"] < 40 else "gemischt"
    lv = (p.get("val") or {}).get("lvl")
    if lv:
        parts["val"] = {"guenstig": 20, "fair": 35, "ambitioniert": 60, "teuer": 85}[lv]
    earn = p.get("earn")
    if earn:
        try:
            days = (datetime.fromisoformat(earn).date() - now.date()).days
            parts["earn"] = 100 if 0 <= days <= 7 else 60 if 0 <= days <= 21 else 0
            info["earnD"] = days
        except ValueError:
            pass
    if "vola" not in parts:
        return None
    w = sum(RISK_W[k] for k in parts)
    s = clamp(sum(RISK_W[k] * v for k, v in parts.items()) / w)
    lbl = "niedrig" if s < 25 else "moderat" if s < 40 else "erhöht" if s < 60 else "hoch" if s < 75 else "sehr hoch"
    return {"s": s, "lbl": lbl, "parts": parts, "info": info}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(timezone.utc)
    P = load("prices.json", {}).get("stocks", {})
    X = load("details.json", {}).get("stocks", {})
    S = load("sec.json", {}).get("stocks", {})
    C = load("congress.json", {}).get("byTk", {})
    M = load("market.json", {})
    SEC = load("sectors.json", {})
    PR = load("profile.json", {})
    wl = {w["tk"]: w for w in load("watchlist.json", {}).get("tickers", [])}
    old = load("score.json", {})
    hist = old.get("hist", {})
    disc = {d["tk"]: {"price": d["price"], "chg": d["chg"], "sma50": d.get("sma50"), "sma200": d.get("sma200"),
                      "hist": d.get("hist"), "hi52": d.get("hi52"),
                      "vol": d.get("vol"), "val": d.get("val"), "mm": d.get("mm"), "wyk": d.get("wyk"),
                      "action": {"lvl": d.get("lvl"), "label": d.get("label"), "rsi": d.get("rsi"), "p20": d.get("p20"),
                                 "ev": d.get("ev")}}
            for d in load("discover.json", {}).get("items", []) if d["tk"] not in P}
    mkt = clamp(M["score"] / 2 * 100) if M.get("score") is not None else None
    out = {}
    today = now.date().isoformat()
    for tk, p in list(P.items()) + list(disc.items()):
        x = X.get(tk) or {}
        sym = (wl.get(tk) or {}).get("finnhub", tk)
        why = []
        sp, sinfo = sector(tk, PR, SEC, why)
        parts = {"tech": tech(p, why), "fund": fund(p, S.get(tk), why), "ana": ana(p, x, why), "sect": sp,
                 "ins": insider(x, C.get(sym), why), "pos": position(x, why), "sent": sentiment(x, now, why), "mkt": mkt}
        have = {k: v for k, v in parts.items() if v is not None}
        if not have or parts["tech"] is None:
            continue
        wsum = sum(W[k] for k in have)
        t = clamp(sum(W[k] * v for k, v in have.items()) / wsum)
        h = hist.setdefault(tk, {})
        h[today] = t
        for d in sorted(h)[:-30]:
            del h[d]
        prev = [v for d, v in sorted(h.items()) if d < today]
        out[tk] = {"t": t, "lbl": label(t), "parts": parts, "cov": round(wsum / sum(W.values()) * 100),
                   "chg": t - prev[-1] if prev else None, "why": why[:6]}
        rk = risk(p, x, S.get(tk), now)
        if rk:
            out[tk]["risk"] = rk
        bo = breakout(p)
        out[tk]["bo"] = bo
        out[tk]["sec"] = sinfo
        out[tk]["hot"] = hot(tk, out[tk], p, bo, sinfo)
    hist = {k: v for k, v in hist.items() if k in out}
    top = sorted((k for k, v in out.items() if v["hot"]["h"] > 0), key=lambda k: (-out[k]["hot"]["h"], -out[k]["hot"]["pts"]))
    for i, k in enumerate(k for k in top if out[k]["hot"]["h"] == 3):   # „sehr interessant“ bleibt die Ausnahme: höchstens 3
        if i >= 3:
            out[k]["hot"]["h"] = 2
    top.sort(key=lambda k: (-out[k]["hot"]["h"], -out[k]["hot"]["pts"]))
    near = sorted((k for k, v in out.items() if v.get("bo") and v["bo"]["st"] in ("aus", "nah") and v["hot"]["h"] > 0
                   or (v.get("bo") and v["bo"]["st"] == "aus")),
                  key=lambda k: (out[k]["bo"]["st"] != "aus", out[k]["bo"]["dist"]))
    res = {"updated": now.isoformat(timespec="minutes"), "weights": W, "names": NAMES, "market": M.get("label"),
           "top": top, "near": near, "stocks": out, "hist": hist}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=0)
    print("Chancen: " + (", ".join(f"{k} {'★' * out[k]['hot']['h']} ({out[k]['hot']['pts']})" for k in top) or "keine")
          + " · kurz vor Ausbruch: " + (", ".join(f"{k} {out[k]['bo']['dist']:+.1f} %" for k in near) or "keine"))
    top = sorted(out.items(), key=lambda z: -z[1]["t"])
    print(f"Gesamtscore für {len(out)} Werte. Oben: " + ", ".join(f"{k} {v['t']}" for k, v in top[:6])
          + " · unten: " + ", ".join(f"{k} {v['t']}" for k, v in top[-4:]))


if __name__ == "__main__":
    main()
