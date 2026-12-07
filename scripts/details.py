#!/usr/bin/env python3
"""Aktien-Scanner: tagesaktuelle News und Analystendaten für die Detail-Tabs.

News: Yahoo Finance (alle Werte, auch Europa/Asien), nur Meldungen der letzten 14 Tage,
die die Aktie wirklich betreffen. Neue Schlagzeilen übersetzt Claude Haiku ins Deutsche
und ordnet sie ein (positiv/negativ/neutral, Relevanz) – nur neue, das kostet Cent-Beträge.
Analysten: Finnhub (US-Werte) – Empfehlungen (monatlich) und, falls der Zugang es erlaubt,
Kursziele. Ergebnis: data/details.json  {updated, stocks: {tk: {news, newsAsOf, rec, tgt}}}

Abfragen werden über den Tag verteilt: jeder Lauf (alle 30 Min.) holt nur die DETAILS_BATCH Werte mit dem
ältesten Stand – so ist jede Aktie rund alle 3 Stunden frisch, und keine Quelle bekommt zu viele Abfragen auf
einmal (keine Sperren). DETAILS_FORCE=1 holt alle.
Je Aktie: News (Yahoo + Finnhub + Alpha Vantage, Duplikate zusammengeführt), Kursziele/Konsens/Kennzahlen,
Leerverkaufsquote und Put/Call-Verhältnis (Yahoo/yfinance), Insider-Käufe/-Verkäufe (Finnhub, SEC-Meldungen).
Einmal pro Stunde: Reddit-Erwähnungen (ApeWisdom). Alpha Vantage (ALPHAVANTAGE_KEY, kostenlos 25/Tag):
höchstens 1 Abfrage pro Lauf, über den Tag verteilt – Kursziel-Ersatz, sonst Nachrichten-Stimmung.
Umgebung: FINNHUB_KEY (optional), ANTHROPIC_API_KEY (optional, sonst englische Schlagzeilen).
"""
import hashlib
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update import get_json  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "details.json")
WATCHLIST = os.path.join(ROOT, "data", "watchlist.json")
DISCOVER = os.path.join(ROOT, "data", "discover.json")
MODEL = "claude-haiku-5-5"
FH = "https://finnhub.io/api/v1/"
MAX_AGE_D = 14
KEEP = 10

SYSTEM = (
    "Du bereitest Börsen-Schlagzeilen für einen deutschen Privatanleger auf. Für jede Meldung: "
    "'de' = sachliche deutsche Übersetzung der Schlagzeile (ein Satz, max. 20 Wörter, nichts erfinden), "
    "'s' = Wirkung auf die genannte Aktie: p (positiv), n (negativ) oder o (neutral/unklar), "
    "'r' = Relevanz für genau diese Aktie von 1 bis 5 (5 = Zahlen, Prognose, Übernahme, große Aufträge, "
    "Regulierung, Analysten-Herab-/Heraufstufung; 1 = Werbung, Ratgeber, Listen wie 'Top-Aktien', "
    "Aktie nur am Rande erwähnt)."
)
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "de": {"type": "string"},
                       "s": {"type": "string", "enum": ["p", "n", "o"]}, "r": {"type": "integer"}},
        "required": ["n", "de", "s", "r"], "additionalProperties": False}}},
    "required": ["items"], "additionalProperties": False,
}


def fh(path, key, **params):
    params["token"] = key
    return get_json(FH + path + "?" + urllib.parse.urlencode(params), tries=2)


def yahoo_news(query, symbols):
    url = ("https://query2.finance.yahoo.com/v1/finance/search?"
           + urllib.parse.urlencode({"q": query, "newsCount": 12, "quotesCount": 0}))
    out = []
    for n in get_json(url).get("news", []):
        rel = {t.upper() for t in (n.get("relatedTickers") or [])}
        if symbols and not (rel & symbols):
            continue
        out.append({"id": n.get("uuid") or n.get("link"), "t": n.get("title", "").strip(),
                    "src": n.get("publisher", ""), "url": n.get("link", ""),
                    "ts": int(n.get("providerPublishTime") or 0)})
    return out


AV_PER_DAY = 22   # Alpha Vantage kostenlos: 25 Abfragen/Tag – etwas Puffer


def put_call(t, today):
    """Put/Call-Verhältnis über die Optionsfälligkeiten der nächsten ~5 Wochen (Volumen und offene Kontrakte)."""
    exps = list(t.options or [])
    if not exps:
        return None
    near = [e for e in exps if (datetime.fromisoformat(e).date() - today).days <= 35][:4] or exps[:1]
    pv = cv = po = co = 0.0
    for e in near:
        c = t.option_chain(e)
        cv += float(c.calls["volume"].fillna(0).sum()); pv += float(c.puts["volume"].fillna(0).sum())
        co += float(c.calls["openInterest"].fillna(0).sum()); po += float(c.puts["openInterest"].fillna(0).sum())
    if not (cv or co):
        return None
    return {"vol": round(pv / cv, 2) if cv >= 100 else None, "oi": round(po / co, 2) if co >= 100 else None,
            "pv": int(pv), "cv": int(cv), "po": int(po), "co": int(co), "exp": len(near), "asOf": today.isoformat()}


def yahoo_info(ysym, options=False):
    """Kursziele, Konsens, Kennzahlen, Leerverkäufe (+ Put/Call) über yfinance (inoffiziell, kann ausfallen)."""
    today = datetime.now(timezone.utc).date()
    try:
        import yfinance as yf
        tko = yf.Ticker(ysym)
        i = tko.info or {}
    except Exception as e:  # noqa: BLE001
        print(f"  ! Yahoo-Daten {ysym}: {e}")
        return None
    div = 100.0 if i.get("currency") in ("GBp", "GBX", "ZAc", "ILA") else 1.0   # Pence -> Pfund
    num = lambda k, f=1.0: round(i[k] * f, 4) if isinstance(i.get(k), (int, float)) else None  # noqa: E731
    out = {}
    if num("targetMeanPrice"):
        out["tgt"] = {"a": num("targetMeanPrice", 1 / div), "md": num("targetMedianPrice", 1 / div) or num("targetMeanPrice", 1 / div),
                      "h": num("targetHighPrice", 1 / div), "l": num("targetLowPrice", 1 / div),
                      "n": i.get("numberOfAnalystOpinions"), "src": "Yahoo", "asOf": today.isoformat()}
    out["yrec"] = {"key": i.get("recommendationKey"), "mean": num("recommendationMean"), "n": i.get("numberOfAnalystOpinions")}
    out["yfund"] = {"pf": num("forwardPE"), "pe": num("trailingPE"), "mc": num("marketCap"),
                    "nm": num("profitMargins", 100), "gm": num("grossMargins", 100), "rg": num("revenueGrowth", 100),
                    "beta": num("beta"), "de": num("debtToEquity"), "cur": i.get("financialCurrency") or i.get("currency"),
                    "asOf": today.isoformat()}
    if i.get("sharesShort") or i.get("shortPercentOfFloat"):
        d = i.get("dateShortInterest")
        out["short"] = {"pf": num("shortPercentOfFloat", 100), "ratio": num("shortRatio"), "sh": i.get("sharesShort"),
                        "prev": i.get("sharesShortPriorMonth"), "ins": num("heldPercentInsiders", 100),
                        "date": datetime.fromtimestamp(d, timezone.utc).date().isoformat() if isinstance(d, (int, float)) else None,
                        "asOf": today.isoformat()}
    if options:
        try:
            pc = put_call(tko, today)
            if pc:
                out["pc"] = pc
        except Exception as e:  # noqa: BLE001
            print(f"  ! Optionen {ysym}: {e}")
    return out if (out.get("tgt") or out["yfund"]["mc"] or out.get("short")) else None


def insider(sym, key, now):
    """Insider-Käufe (P) und -Verkäufe (S) am offenen Markt der letzten 90 Tage (Finnhub, aus SEC-Formular 4)."""
    r = fh("stock/insider-transactions", key, symbol=sym, **{"from": (now - timedelta(days=90)).date().isoformat(),
                                                             "to": now.date().isoformat()}) or {}
    tx = [x for x in (r.get("data") or []) if x.get("transactionCode") in ("P", "S") and x.get("change")]
    seen, rows = set(), []
    for x in tx:   # Finnhub liefert Meldungen teils doppelt
        k = (x.get("name"), x.get("transactionDate"), x.get("change"), x.get("transactionPrice"))
        if k not in seen:
            seen.add(k)
            rows.append(x)
    val = lambda x: abs(x.get("change") or 0) * (x.get("transactionPrice") or 0)  # noqa: E731
    b = [x for x in rows if x["transactionCode"] == "P"]
    s_ = [x for x in rows if x["transactionCode"] == "S"]
    rows.sort(key=lambda x: x.get("transactionDate") or "", reverse=True)
    return {"bN": len(b), "bP": len({x.get("name") for x in b}), "bV": round(sum(map(val, b))),
            "sN": len(s_), "sP": len({x.get("name") for x in s_}), "sV": round(sum(map(val, s_))),
            "last": [{"n": (x.get("name") or "").title(), "d": x.get("transactionDate"), "c": x["transactionCode"],
                      "sh": x.get("change"), "p": x.get("transactionPrice")} for x in rows[:6]],
            "days": 90, "asOf": now.date().isoformat()}


def reddit_map():
    """Erwähnungen auf Reddit (r/wallstreetbets, r/stocks, …) der letzten 24 h über ApeWisdom – eine Abfrage pro Seite."""
    out, page, pages = {}, 1, 1
    while page <= min(pages, 8):
        d = get_json(f"https://apewisdom.io/api/v1.0/filter/all-stocks/page/{page}", tries=2)
        pages = int(d.get("pages") or 1)
        for x in d.get("results", []):
            out[x["ticker"].upper()] = {"rank": x.get("rank"), "m": int(x.get("mentions") or 0),
                                        "m24": int(x.get("mentions_24h_ago") or 0), "up": int(x.get("upvotes") or 0),
                                        "r24": x.get("rank_24h_ago"), "name": x.get("name")}
        page += 1
        time.sleep(0.5)
    return out


AV_LABEL = lambda v: ("bullisch" if v >= 0.35 else "eher bullisch" if v >= 0.15 else "neutral" if v > -0.15  # noqa: E731
                      else "eher bärisch" if v > -0.35 else "bärisch")


def av_call(fn, av, key, **params):
    """Eine Alpha-Vantage-Abfrage; merkt sich Premium-Funktionen und das Tageslimit."""
    av["used"] += 1
    av["last"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
    d = get_json("https://www.alphavantage.co/query?" + urllib.parse.urlencode({"function": fn, "apikey": key, **params}), tries=1)
    msg = d.get("Note") or d.get("Information") or d.get("Error Message")
    if msg and len(d) <= 2:
        low = msg.lower()
        if "rate limit" in low or "requests per day" in low or "call frequency" in low:
            av["used"] = AV_PER_DAY
            av["msg"] = "Tageslimit erreicht"
        elif "premium endpoint" in low:
            av.setdefault("premium", [])
            if fn not in av["premium"]:
                av["premium"].append(fn)
            av["msg"] = f"{fn}: nur mit Bezahl-Zugang"
        elif "limit" in low:
            av["used"] = AV_PER_DAY
            av["msg"] = "Tageslimit erreicht"
        else:
            av["msg"] = msg[:140]
        print(f"  ! Alpha Vantage {fn}: {msg[:140]}")
        return None
    av.setdefault("ok", [])
    if fn not in av["ok"]:
        av["ok"].append(fn)
    av.pop("msg", None)
    return d


def av_news(sym, d, cutoff):
    items, scores = [], []
    for f in (d.get("feed") or [])[:30]:
        ts_ = next((x for x in f.get("ticker_sentiment", []) if x.get("ticker") == sym), None)
        if not ts_ or float(ts_.get("relevance_score") or 0) < 0.25:
            continue
        sc = float(ts_.get("ticker_sentiment_score") or 0)
        t = int(datetime.strptime(f["time_published"][:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp())
        scores.append(sc)
        if t >= cutoff and f.get("title"):
            items.append({"id": "av" + hashlib.md5(f.get("url", "").encode()).hexdigest()[:12], "t": f["title"].strip(),
                          "src": f.get("source", ""), "url": f.get("url", ""), "ts": t, "avs": round(sc, 3)})
    summ = None
    if scores:
        v = sum(scores) / len(scores)
        summ = {"score": round(v, 3), "label": AV_LABEL(v), "n": len(scores),
                "pos": sum(1 for x in scores if x >= 0.15), "neg": sum(1 for x in scores if x <= -0.15),
                "asOf": datetime.now(timezone.utc).date().isoformat()}
    return items[:10], summ


def merge_news(cur, extra):
    """Neue Meldungen anhängen, Duplikate (gleiche Schlagzeile oder gleicher Link) zusammenführen."""
    heads = {n["t"].lower().strip() for n in cur}
    urls = {n.get("url") for n in cur if n.get("url")}
    add = []
    for n in extra:
        h = n["t"].lower().strip()
        if h in heads or (n.get("url") and n["url"] in urls):
            continue
        heads.add(h)
        urls.add(n.get("url"))
        add.append(n)
    return add


def translate(items):
    """items: [(tk, name, news)] -> setzt news['de'], ['s'], ['r']."""
    if not items or not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return 0
    import anthropic
    client = anthropic.Anthropic()
    done = 0
    for i in range(0, len(items), 60):
        chunk = items[i:i + 60]
        lines = [f"[{j}] {name} ({tk}): {n['t']}" for j, (tk, name, n) in enumerate(chunk)]
        try:
            resp = client.messages.create(
                model=MODEL, max_tokens=8000,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM, messages=[{"role": "user", "content": "\n".join(lines)}])
            if resp.stop_reason == "refusal":
                continue
            data = json.loads(next(b.text for b in resp.content if b.type == "text"))
            for it in data.get("items", []):
                if 0 <= it["n"] < len(chunk):
                    n = chunk[it["n"]][2]
                    n["de"], n["s"], n["r"] = it["de"].strip(), it["s"], max(1, min(5, it["r"]))
                    done += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ! Übersetzung: {e}")
    return done


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:  # noqa: BLE001
        old = {}
    force = os.environ.get("DETAILS_FORCE") == "1"
    every = float(os.environ.get("DETAILS_EVERY_H", "") or 0.4)
    batch = int(os.environ.get("DETAILS_BATCH", "") or 14)
    if old.get("updated") and not force:
        age = (now - datetime.fromisoformat(old["updated"])).total_seconds() / 3600
        if age < every:
            print(f"Letzter Abruf vor {age * 60:.0f} Min. (< {every * 60:.0f} Min.) – nichts zu tun.")
            return
    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]
    try:
        with open(DISCOVER, encoding="utf-8") as f:
            wl = wl + [{"tk": d["tk"], "name": d["name"]} for d in json.load(f).get("items", [])
                       if d["tk"] not in {x["tk"] for x in wl}]
    except Exception:  # noqa: BLE001
        pass
    key = os.environ.get("FINNHUB_KEY", "").strip()
    ostocks = old.get("stocks", {})
    # Rotation: nur die Werte mit dem ältesten Stand holen
    order = sorted(wl, key=lambda it: (ostocks.get(it["tk"]) or {}).get("at") or "")
    sel = {it["tk"] for it in (order if force else order[:batch])}
    print(f"Hole {len(sel)} von {len(wl)} Werten: {', '.join(it['tk'] for it in order if it['tk'] in sel)}")
    stocks, todo = {}, []
    cutoff = (now - timedelta(days=MAX_AGE_D)).timestamp()
    need_av = []
    for item in wl:
        tk, name = item["tk"], item.get("name", item["tk"])
        o = ostocks.get(tk, {})
        if tk not in sel and o:
            stocks[tk] = o
            continue
        ysym = item.get("yahoo", tk)
        us = not item.get("yahoo")
        rec = {k: v for k, v in o.items() if k in ("avs", "rd")}
        rec["tk"] = tk
        # --- News: Yahoo + Finnhub (US), Duplikate zusammenführen ---
        known = {n["id"]: n for n in o.get("news", [])}
        try:
            syms = {ysym.upper(), tk.upper()}
            got = yahoo_news(name if item.get("yahoo") else tk, syms)
            if not got:   # z. B. GOOGL (Yahoo verknüpft GOOG) oder Auslandswerte: nach Name suchen
                got = yahoo_news(name, set())[:4]
            if key and us:
                try:
                    fn = fh("company-news", key, symbol=item.get("finnhub", tk),
                            **{"from": (now - timedelta(days=7)).date().isoformat(), "to": today}) or []
                    got += merge_news(got, [{"id": f"fh{x.get('id')}", "t": (x.get("headline") or "").strip(),
                                             "src": x.get("source", ""), "url": x.get("url", ""),
                                             "ts": int(x.get("datetime") or 0)} for x in fn if x.get("headline")])
                except Exception as e:  # noqa: BLE001
                    print(f"  ! Finnhub-News {tk}: {e}")
                time.sleep(1.05)
            got = sorted(got, key=lambda n: -n["ts"])[:14]
            news = []
            for n in got:
                if n["ts"] < cutoff or not n["t"]:
                    continue
                if n["id"] in known and known[n["id"]].get("de"):
                    n = known[n["id"]]
                else:
                    todo.append((tk, name, n))
                news.append(n)
            # ältere bekannte Meldungen (auch von Alpha Vantage) behalten, solange sie jünger als 14 Tage sind
            news += merge_news(news, [n for n in o.get("news", []) if n["ts"] >= cutoff])
            rec["news"] = news
            rec["newsAsOf"] = now.isoformat(timespec="minutes")
        except Exception as e:  # noqa: BLE001
            print(f"  ! News {tk}: {e}")
            rec["news"] = [n for n in o.get("news", []) if n["ts"] >= cutoff]
            rec["newsAsOf"] = o.get("newsAsOf")
        time.sleep(0.3)
        # --- Analysten-Empfehlungen und Insider (Finnhub, nur US) ---
        for k_ in ("rec", "tgt", "ins", "short", "pc", "yfund", "yrec"):
            if o.get(k_):
                rec[k_] = o[k_]
        if key and us:
            sym = item.get("finnhub", tk)
            try:
                r = fh("stock/recommendation", key, symbol=sym)
                if r:
                    r0 = r[0]
                    rec["rec"] = {k: r0.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
                    rec["rec"]["period"] = r0.get("period")
                    if len(r) > 1:
                        rec["rec"]["prev"] = {k: r[1].get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
                    rec["rec"]["asOf"] = today
            except Exception as e:  # noqa: BLE001
                print(f"  ! Empfehlungen {tk}: {e}")
            time.sleep(1.05)
            try:
                rec["ins"] = insider(sym, key, now)
            except Exception as e:  # noqa: BLE001
                print(f"  ! Insider {tk}: {e}")
            time.sleep(1.05)
        # --- Kursziele, Konsens, Kennzahlen, Leerverkäufe, Put/Call (Yahoo Finance) ---
        yi = yahoo_info(ysym, options=us)
        if yi:
            if not yi.get("tgt") and (o.get("tgt") or {}).get("src") == "Yahoo":
                yi.pop("tgt", None)          # letzter Yahoo-Stand bleibt (mit altem Datum) stehen
            rec.update(yi)
        rec["at"] = now.isoformat(timespec="minutes")
        need_av.append((tk, item, rec))
        stocks[tk] = rec
    # --- Reddit-Erwähnungen (einmal pro Stunde, eine Abfrage pro Seite) ---
    reddit = old.get("reddit") or {}
    ra = (now - datetime.fromisoformat(reddit["asOf"])).total_seconds() / 3600 if reddit.get("asOf") else 99
    if force or ra >= 0.95:
        try:
            rm = reddit_map()
            try:   # nur echte Kandidaten (Watchlist + Nasdaq 100), sonst stören Wörter wie "CIA" oder "PB"
                with open(os.path.join(ROOT, "data", "universe.json"), encoding="utf-8") as f:
                    uni = {(u.get("tk") if isinstance(u, dict) else str(u)).upper() for u in json.load(f).get("list", [])}
            except Exception:  # noqa: BLE001
                uni = set()
            uni |= {it.get("finnhub", it["tk"]).upper() for it in wl if not it.get("yahoo")}
            hot = sorted(((t, v) for t, v in rm.items() if t in uni and v["m"] >= 10 and v["m"] >= 2 * max(v["m24"], 4)),
                         key=lambda z: -z[1]["m"] / max(z[1]["m24"], 5))[:10]
            reddit = {"asOf": now.isoformat(timespec="minutes"), "src": "ApeWisdom (Reddit)", "n": len(rm),
                      "top": [{"tk": t, **v} for t, v in sorted(rm.items(), key=lambda z: z[1]["rank"] or 999)[:15]],
                      "hot": [{"tk": t, **v} for t, v in hot]}
            for item in wl:
                tk = item["tk"]
                if tk in stocks and not item.get("yahoo"):
                    v = rm.get(item.get("finnhub", tk).upper())
                    stocks[tk]["rd"] = {**(v or {"m": 0, "m24": 0, "rank": None}), "asOf": reddit["asOf"]}
            print(f"  Reddit: {len(rm)} Aktien erwähnt, auffällig: {', '.join(t for t, _ in hot) or '–'}")
        except Exception as e:  # noqa: BLE001
            print(f"  ! Reddit (ApeWisdom): {e}")
    # --- Alpha Vantage: höchstens 1 Abfrage pro Lauf (Test: 3), über den Tag verteilt ---
    av = old.get("av") or {}
    if av.get("date") != today:
        av = {"date": today, "used": 0, "ok": av.get("ok", [])}   # Premium-Sperren täglich neu prüfen
    av_key = os.environ.get("ALPHAVANTAGE_KEY", "").strip()
    av["key"] = bool(av_key)
    calls = 3 if force else 1
    while av_key and calls > 0 and av["used"] < AV_PER_DAY:
        calls -= 1
        miss = [(tk, item, rec) for tk, item, rec in need_av
                if (rec.get("tgt") or {}).get("asOf") != today and not item.get("yahoo")]
        try:
            if miss and "OVERVIEW" not in av.get("premium", []):
                tk, item, rec = miss[0]
                ov = av_call("OVERVIEW", av, av_key, symbol=item.get("finnhub", tk))
                v = float((ov or {}).get("AnalystTargetPrice") or 0)
                if v > 0:
                    rec["tgt"] = {"a": v, "md": v, "h": None, "l": None, "n": None, "src": "Alpha Vantage", "asOf": today}
                    print(f"  Alpha Vantage: {tk} Kursziel {v}")
                elif ov is not None:
                    rec.setdefault("tgt", None)
                    need_av = [z for z in need_av if z[0] != tk]
            elif "NEWS_SENTIMENT" not in av.get("premium", []):
                us_tk = [it for it in wl if not it.get("yahoo") and it["tk"] in stocks]
                it = min(us_tk, key=lambda it: (stocks[it["tk"]].get("avs") or {}).get("at") or "")
                tk, sym = it["tk"], it.get("finnhub", it["tk"])
                d = av_call("NEWS_SENTIMENT", av, av_key, tickers=sym, limit="50", sort="LATEST")
                if d is not None:
                    items, summ = av_news(sym, d, cutoff)
                    rec = stocks[tk]
                    add = merge_news(rec.get("news", []), items)
                    rec["news"] = rec.get("news", []) + add
                    todo += [(tk, it.get("name", tk), n) for n in add]
                    rec["avs"] = {**(summ or {"n": 0, "label": "keine Meldungen", "asOf": today}),
                                  "at": now.isoformat(timespec="minutes")}
                    print(f"  Alpha Vantage News {tk}: {len(items)} Meldungen, {len(add)} neu, Stimmung {(summ or {}).get('label')}")
            else:
                break
        except Exception as e:  # noqa: BLE001
            print(f"  ! Alpha Vantage: {e}")
            break
        time.sleep(1.5)
    n_tr = translate(todo)
    for rec in stocks.values():
        good = [n for n in rec.get("news", []) if (n.get("r") or 3) >= 2]
        rec["news"] = sorted(good, key=lambda n: -n["ts"])[:KEEP]
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "av": av, "reddit": reddit,
                   "batch": sorted(sel), "stocks": stocks}, f, ensure_ascii=False, indent=0)
    print(f"Fertig: {len(sel)} von {len(stocks)} Werten neu geholt, {len(todo)} neue News ({n_tr} übersetzt), "
          f"Kursziele heute für {sum(1 for r in stocks.values() if (r.get('tgt') or {}).get('asOf') == today)}, "
          f"Insider für {sum(1 for r in stocks.values() if r.get('ins'))}, Put/Call für {sum(1 for r in stocks.values() if r.get('pc'))}, "
          f"Alpha Vantage heute {av['used']}/{AV_PER_DAY}{' (' + av['msg'] + ')' if av.get('msg') else ''}.")


if __name__ == "__main__":
    main()
