#!/usr/bin/env python3
"""Aktien-Scanner: tagesaktuelle News und Analystendaten für die Detail-Tabs.

News: Yahoo Finance (alle Werte, auch Europa/Asien), nur Meldungen der letzten 14 Tage,
die die Aktie wirklich betreffen. Neue Schlagzeilen übersetzt Claude Haiku ins Deutsche
und ordnet sie ein (positiv/negativ/neutral, Relevanz) – nur neue, das kostet Cent-Beträge.
Analysten: Finnhub (US-Werte) – Empfehlungen (monatlich) und, falls der Zugang es erlaubt,
Kursziele. Ergebnis: data/details.json  {updated, stocks: {tk: {news, newsAsOf, rec, tgt}}}

Läuft im Eilmeldungs-Ablauf, aber höchstens alle DETAILS_EVERY_H Stunden (Standard 2,5 = rund 9x am Tag).
Kursziele/Konsens/Kennzahlen: Yahoo Finance (yfinance), Ersatz Alpha Vantage (ALPHAVANTAGE_KEY, max. 22/Tag).
Umgebung: FINNHUB_KEY (optional), ANTHROPIC_API_KEY (optional, sonst englische Schlagzeilen).
"""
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
KEEP = 8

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


def yahoo_info(ysym):
    """Kursziele, Analysten-Konsens und Kennzahlen über yfinance (inoffiziell, kann ausfallen)."""
    try:
        import yfinance as yf
        i = yf.Ticker(ysym).info or {}
    except Exception as e:  # noqa: BLE001
        print(f"  ! Yahoo-Daten {ysym}: {e}")
        return None
    div = 100.0 if i.get("currency") in ("GBp", "GBX", "ZAc", "ILA") else 1.0   # Pence -> Pfund
    num = lambda k, f=1.0: round(i[k] * f, 4) if isinstance(i.get(k), (int, float)) else None  # noqa: E731
    out = {}
    if num("targetMeanPrice"):
        out["tgt"] = {"a": num("targetMeanPrice", 1 / div), "md": num("targetMedianPrice", 1 / div) or num("targetMeanPrice", 1 / div),
                      "h": num("targetHighPrice", 1 / div), "l": num("targetLowPrice", 1 / div),
                      "n": i.get("numberOfAnalystOpinions"), "src": "Yahoo",
                      "asOf": datetime.now(timezone.utc).date().isoformat()}
    out["yrec"] = {"key": i.get("recommendationKey"), "mean": num("recommendationMean"), "n": i.get("numberOfAnalystOpinions")}
    out["yfund"] = {"pf": num("forwardPE"), "pe": num("trailingPE"), "mc": num("marketCap"),
                    "nm": num("profitMargins", 100), "gm": num("grossMargins", 100), "rg": num("revenueGrowth", 100),
                    "beta": num("beta"), "de": num("debtToEquity"), "cur": i.get("financialCurrency") or i.get("currency"),
                    "asOf": datetime.now(timezone.utc).date().isoformat()}
    return out if (out.get("tgt") or out["yfund"]["mc"]) else None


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
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:  # noqa: BLE001
        old = {}
    every = float(os.environ.get("DETAILS_EVERY_H", "") or 2.5)
    if old.get("updated") and os.environ.get("DETAILS_FORCE") != "1":
        age = (now - datetime.fromisoformat(old["updated"])).total_seconds() / 3600
        if age < every:
            print(f"Details sind {age:.1f} h alt (< {every} h) – nichts zu tun.")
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
    stocks, todo = {}, []
    cutoff = (now - timedelta(days=MAX_AGE_D)).timestamp()
    need_av = []
    for item in wl:
        tk, name = item["tk"], item.get("name", item["tk"])
        ysym = item.get("yahoo", tk)
        o = ostocks.get(tk, {})
        rec = {"tk": tk}
        # --- News ---
        known = {n["id"]: n for n in o.get("news", [])}
        try:
            syms = {ysym.upper(), tk.upper()}
            got = yahoo_news(name if item.get("yahoo") else tk, syms)
            if not got:   # z. B. GOOGL (Yahoo verknüpft GOOG) oder Auslandswerte: nach Name suchen
                got = yahoo_news(name, set())[:4]
            if key and not item.get("yahoo"):   # zusätzlich Finnhub-Firmennachrichten (US-Werte)
                try:
                    fn = fh("company-news", key, symbol=item.get("finnhub", tk),
                            **{"from": (now - timedelta(days=7)).date().isoformat(), "to": now.date().isoformat()}) or []
                    heads = {n["t"].lower() for n in got}
                    for x in fn:
                        h = (x.get("headline") or "").strip()
                        if h and h.lower() not in heads:
                            heads.add(h.lower())
                            got.append({"id": f"fh{x.get('id')}", "t": h, "src": x.get("source", ""),
                                        "url": x.get("url", ""), "ts": int(x.get("datetime") or 0)})
                except Exception as e:  # noqa: BLE001
                    print(f"  ! Finnhub-News {tk}: {e}")
                time.sleep(1.05)
            got = sorted(got, key=lambda n: -n["ts"])[:12]
            news = []
            for n in got:
                if n["ts"] < cutoff or not n["t"]:
                    continue
                if n["id"] in known and known[n["id"]].get("de"):
                    n = known[n["id"]]
                else:
                    todo.append((tk, name, n))
                news.append(n)
            # ältere bekannte Meldungen behalten, falls Yahoo sie nicht mehr liefert
            ids = {n["id"] for n in news}
            news += [n for n in o.get("news", []) if n["id"] not in ids and n["ts"] >= cutoff]
            rec["news"] = news
            rec["newsAsOf"] = now.isoformat(timespec="minutes")
        except Exception as e:  # noqa: BLE001
            print(f"  ! News {tk}: {e}")
            rec["news"] = [n for n in o.get("news", []) if n["ts"] >= cutoff]
            rec["newsAsOf"] = o.get("newsAsOf")
        time.sleep(0.3)
        # --- Analysten (Finnhub, nur US) ---
        rec["rec"], rec["tgt"] = o.get("rec"), o.get("tgt")
        if key and not item.get("yahoo"):
            sym = item.get("finnhub", tk)
            try:
                r = fh("stock/recommendation", key, symbol=sym)
                if r:
                    r0 = r[0]
                    rec["rec"] = {k: r0.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
                    rec["rec"]["period"] = r0.get("period")
                    if len(r) > 1:
                        rec["rec"]["prev"] = {k: r[1].get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
                    rec["rec"]["asOf"] = now.date().isoformat()
            except Exception as e:  # noqa: BLE001
                print(f"  ! Empfehlungen {tk}: {e}")
            time.sleep(1.05)
        # --- Kursziele, Konsens und Kennzahlen von Yahoo Finance (alle Börsen) ---
        yi = yahoo_info(ysym)
        if yi:
            rec.update(yi)
        elif o.get("tgt") and o["tgt"].get("src") == "Yahoo":
            rec["tgt"] = o["tgt"]          # letzter Yahoo-Stand bleibt (mit altem Datum) stehen
            rec["yfund"] = o.get("yfund")
        need_av.append((tk, item, rec))
        stocks[tk] = rec
    # --- Ersatzquelle Alpha Vantage (max. AV_PER_DAY Abfragen pro Tag, nur US-Werte ohne aktuelles Yahoo-Kursziel) ---
    av = old.get("av") or {}
    if av.get("date") != now.date().isoformat():
        av = {"date": now.date().isoformat(), "used": 0}
    av_key = os.environ.get("ALPHAVANTAGE_KEY", "").strip()
    today = now.date().isoformat()
    for tk, item, rec in need_av:
        t = rec.get("tgt") or {}
        if t.get("asOf") == today or item.get("yahoo") or not av_key or av["used"] >= AV_PER_DAY:
            continue
        av["used"] += 1
        try:
            ov = get_json("https://www.alphavantage.co/query?" + urllib.parse.urlencode(
                {"function": "OVERVIEW", "symbol": item.get("finnhub", tk), "apikey": av_key}), tries=1)
            v = float(ov.get("AnalystTargetPrice") or 0)
            if v > 0:
                rec["tgt"] = {"a": v, "md": v, "h": None, "l": None, "n": None, "src": "Alpha Vantage", "asOf": today}
                print(f"  Alpha Vantage: {tk} Kursziel {v}")
            elif ov.get("Note") or ov.get("Information"):
                print(f"  ! Alpha Vantage Limit: {(ov.get('Note') or ov.get('Information'))[:120]}")
                break
        except Exception as e:  # noqa: BLE001
            print(f"  ! Alpha Vantage {tk}: {e}")
        time.sleep(1.5)
    n_tr = translate(todo)
    for rec in stocks.values():
        good = [n for n in rec["news"] if (n.get("r") or 3) >= 2]
        rec["news"] = sorted(good, key=lambda n: -n["ts"])[:KEEP]
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "av": av,
                   "stocks": stocks}, f, ensure_ascii=False, indent=0)
    print(f"Fertig: {len(stocks)} Werte, {sum(len(r['news']) for r in stocks.values())} News "
          f"({len(todo)} neu, {n_tr} übersetzt), Empfehlungen für {sum(1 for r in stocks.values() if r.get('rec'))}, "
          f"Kursziele für {sum(1 for r in stocks.values() if (r.get('tgt') or {}).get('asOf') == today)} (Yahoo/Alpha Vantage), "
          f"Alpha Vantage heute {av['used']}/{AV_PER_DAY}.")


if __name__ == "__main__":
    main()
