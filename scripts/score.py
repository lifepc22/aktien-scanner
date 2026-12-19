#!/usr/bin/env python3
"""Aktien-Scanner: Gesamtscore 0–100 je Aktie aus allen Datenquellen.

Sieben Bausteine (je 0–100, 50 = neutral), fehlende Bausteine werden weggelassen und die Gewichte neu verteilt:
  Technik 25 %        Minervini-Trendvorlage, relative Stärke, Wyckoff, Tagesereignisse, 20-Tage-Momentum, Volumen
  Fundamental 20 %    Bewertung (KGV/PEG-Regel), SEC-Zahlen: Wachstum, Free-Cashflow-Marge, Netto-Cash, Rückkäufe
  Analysten 15 %      Empfehlungen und Hoch-/Herabstufungen (gegen den üblichen Optimismus normiert), Kursziel-Abstand
  Insider/Politik 10 % Insider-Käufe/-Verkäufe (90 T.), Käufe/Verkäufe von US-Abgeordneten (90 T.)
  Positionierung 10 % Leerverkaufsquote, Put/Call-Verhältnis
  Stimmung 10 %       Einordnung der News (7 T.), Alpha-Vantage-Stimmung, Reddit-Aufmerksamkeit
  Marktumfeld 10 %    Marktampel (gleich für alle Aktien)
Ergebnis: data/score.json {updated, weights, stocks: {tk: {t, lbl, parts, why, cov}}, hist: {tk: {datum: t}}}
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
W = {"tech": 25, "fund": 20, "ana": 15, "ins": 10, "pos": 10, "sent": 10, "mkt": 10}
NAMES = {"tech": "Technik", "fund": "Fundamental", "ana": "Analysten", "ins": "Insider & Politik",
         "pos": "Positionierung", "sent": "Stimmung", "mkt": "Marktumfeld"}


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
        parts = {"tech": tech(p, why), "fund": fund(p, S.get(tk), why), "ana": ana(p, x, why),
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
    hist = {k: v for k, v in hist.items() if k in out}
    res = {"updated": now.isoformat(timespec="minutes"), "weights": W, "names": NAMES, "market": M.get("label"),
           "stocks": out, "hist": hist}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=0)
    top = sorted(out.items(), key=lambda z: -z[1]["t"])
    print(f"Gesamtscore für {len(out)} Werte. Oben: " + ", ".join(f"{k} {v['t']}" for k, v in top[:6])
          + " · unten: " + ", ".join(f"{k} {v['t']}" for k, v in top[-4:]))


if __name__ == "__main__":
    main()
