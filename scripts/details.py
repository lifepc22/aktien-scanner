#!/usr/bin/env python3
"""Aktien-Scanner: tagesaktuelle News und Analystendaten für die Detail-Tabs.

News: Yahoo Finance (alle Werte, auch Europa/Asien), nur Meldungen der letzten 14 Tage,
die die Aktie wirklich betreffen. Neue Schlagzeilen übersetzt Claude Haiku ins Deutsche
und ordnet sie ein (positiv/negativ/neutral, Relevanz) – nur neue, das kostet Cent-Beträge.
Analysten: Finnhub (US-Werte) – Empfehlungen (monatlich) und, falls der Zugang es erlaubt,
Kursziele. Ergebnis: data/details.json  {updated, stocks: {tk: {news, newsAsOf, rec, tgt}}}

Läuft im Eilmeldungs-Ablauf, aber höchstens alle DETAILS_EVERY_H Stunden (Standard 4).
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
    every = float(os.environ.get("DETAILS_EVERY_H", "") or 4)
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
    tgt_ok = None   # wird beim ersten Versuch festgestellt (Kursziele sind bei Finnhub evtl. kostenpflichtig)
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
            if tgt_ok is not False:
                try:
                    t = fh("stock/price-target", key, symbol=sym)
                    if t and t.get("targetMean"):
                        rec["tgt"] = {"a": t["targetMean"], "md": t.get("targetMedian") or t["targetMean"],
                                      "h": t.get("targetHigh"), "l": t.get("targetLow"),
                                      "n": t.get("numberAnalysts"), "upd": t.get("lastUpdated"),
                                      "asOf": now.date().isoformat()}
                        tgt_ok = True
                    elif tgt_ok is None:
                        tgt_ok = False
                except Exception as e:  # noqa: BLE001
                    if tgt_ok is None:
                        print(f"  ! Kursziele bei Finnhub nicht verfügbar ({e}) – werden übersprungen.")
                        tgt_ok = False
                time.sleep(1.05)
        stocks[tk] = rec
    n_tr = translate(todo)
    for rec in stocks.values():
        good = [n for n in rec["news"] if (n.get("r") or 3) >= 2]
        rec["news"] = sorted(good, key=lambda n: -n["ts"])[:KEEP]
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "tgtSource": "Finnhub" if tgt_ok else None,
                   "stocks": stocks}, f, ensure_ascii=False, indent=0)
    print(f"Fertig: {len(stocks)} Werte, {sum(len(r['news']) for r in stocks.values())} News "
          f"({len(todo)} neu, {n_tr} übersetzt), Empfehlungen für {sum(1 for r in stocks.values() if r.get('rec'))}, "
          f"Kursziele {'ja' if tgt_ok else 'nein'}.")


if __name__ == "__main__":
    main()
