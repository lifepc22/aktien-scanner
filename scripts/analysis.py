#!/usr/bin/env python3
"""Aktien-Scanner: Einschätzungstexte (Fazit, Risiken, Bilanz) aus aktuellen Daten neu schreiben.

Ersetzt die festen Texte der Tiefenanalyse vom August. Alle Zahlen kommen fertig aus
data/prices.json (Kurse, Signale, Bewertung, Kennzahlen) und data/details.json (Kursziele,
Analysten, deutsche News). Claude Haiku formuliert daraus nur die Texte und erfindet nichts.

Neu geschrieben wird ein Text, wenn er fehlt, älter als REFRESH_D Tage ist, neue
Quartalszahlen da sind oder sich die Signal-Stufe geändert hat – höchstens MAX_PER_RUN pro Lauf.
Ergebnis: data/analysis.json  {tk: {fazit, risiken, bilanz, bilanzKlasse, asOf, basis, model}}
Umgebung: ANTHROPIC_API_KEY (ohne Key passiert nichts). ANALYSIS_FORCE=1 schreibt alle neu.
"""
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "analysis.json")
MODEL = "claude-haiku-5-5"
REFRESH_D = 3
MAX_PER_RUN = 30

SYSTEM = (
    "Du schreibst für einen privaten Aktien-Scanner kurze, sachliche Einschätzungen auf Deutsch für einen "
    "Privatanleger. Du bekommst ausschließlich fertig berechnete, aktuelle Fakten. Nutze nur diese Fakten, "
    "erfinde keine Zahlen, Ereignisse oder Produkte, rechne nichts neu. Wenn Daten fehlen, lass das Thema weg. "
    "Keine Kauf- oder Verkaufsempfehlung, kein Markdown, keine Aufzählungszeichen.\n"
    "fazit: 3 bis 4 Sätze (max. 80 Wörter): Wie steht die Aktie gerade da (Trend/Signal), wie ist sie bewertet, "
    "was sagen Analysten und Kursziel, was ist aktuell das wichtigste Thema aus den News. Insider-Käufe, eine auffällige Leerverkaufsquote (über 10 %), ein extremes Put/Call-Verhältnis oder auffällig viele Reddit-Erwähnungen nur erwähnen, wenn sie wirklich auffallen.\n"
    "risiken: 1 bis 2 Sätze (max. 40 Wörter) zu den größten konkreten Risiken laut den Fakten.\n"
    "bilanz: höchstens 6 Wörter zur finanziellen Stärke (z. B. 'Netto-Cash, sehr profitabel' oder "
    "'hohe Verschuldung, Verluste'); bilanzKlasse: g (solide), a (beobachten) oder r (angespannt) – "
    "nur aus Verschuldung, Marge und Liquidität ableiten; ohne diese Daten 'a' und bilanz 'keine Bilanzdaten'.\n"
    "chips: 2 bis 3 sehr kurze Hinweise (je max. 8 Wörter) mit Typ ok (positiv), warn (Achtung) oder bad (negativ)."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "fazit": {"type": "string"}, "risiken": {"type": "string"}, "bilanz": {"type": "string"},
        "bilanzKlasse": {"type": "string", "enum": ["g", "a", "r"]},
        "chips": {"type": "array", "items": {"type": "object", "properties": {
            "typ": {"type": "string", "enum": ["ok", "warn", "bad"]}, "text": {"type": "string"}},
            "required": ["typ", "text"], "additionalProperties": False}},
    },
    "required": ["fazit", "risiken", "bilanz", "bilanzKlasse", "chips"],
    "additionalProperties": False,
}


def load(name, default):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


MARKET = {}
SEC, CONG, SCORE = {}, {}, {}


def facts(tk, name, p, x):
    a, v = p.get("action") or {}, p.get("val") or {}
    f, yf, t = v.get("fund") or {}, (x or {}).get("yfund") or {}, (x or {}).get("tgt") or {}
    L = [f"Aktie: {name} ({tk}), Schlusskurs {p.get('price')} {p.get('currency') or ''} am {p.get('asOf')}, "
         f"Tagesänderung {p.get('chg')} %"]
    if p.get("hi52"):
        L.append(f"52-Wochen-Hoch {p['hi52']}, -Tief {p.get('lo52')}; Abstand zum Hoch {round((p['price'] / p['hi52'] - 1) * 100, 1)} %")
    if a:
        L.append(f"Trend-Signal: {a.get('label')} – " + "; ".join(a.get("why") or []) + f" (Trend {a.get('trend')}, RSI {a.get('rsi')})")
    if p.get("vol"):
        L.append(f"Handelsvolumen zuletzt {p['vol'].get('rvol')}x des 50-Tage-Schnitts")
    if v:
        L.append(f"Bewertung (Regel): {v.get('label')} – " + "; ".join(v.get("why") or []))
    k = {"KGV ttm": v.get("pe") or yf.get("pe"), "KGV erwartet": yf.get("pf"), "KUV": v.get("ps"), "PEG": v.get("peg"),
         "Umsatzwachstum 12M %": v.get("revG"), "Umsatz Quartal vs. Vorjahr %": f.get("revQ") or yf.get("rg"),
         "Gewinn je Aktie Quartal vs. Vorjahr %": f.get("epsQ"), "Bruttomarge %": f.get("gm") or yf.get("gm"),
         "Nettomarge %": f.get("nm") if f.get("nm") is not None else yf.get("nm"),
         "Schulden/Eigenkapital": f.get("debtEq") if f.get("debtEq") is not None else (yf.get("de") / 100 if yf.get("de") else None),
         "Liquiditätsgrad (current ratio)": f.get("cur"), "Beta": f.get("beta") or yf.get("beta"), "Dividendenrendite %": f.get("dy")}
    L.append("Kennzahlen: " + ", ".join(f"{a_} {b}" for a_, b in k.items() if b is not None))
    last = v.get("last") or {}
    if last:
        L.append(f"Letztes Quartal (bis {last.get('period')}): Gewinn je Aktie {last.get('actual')} vs. erwartet "
                 f"{last.get('estimate')} ({last.get('surprise')} %), {last.get('beats')} von {last.get('of')} Quartalen übertroffen")
    if p.get("earn"):
        L.append(f"Nächster Zahlentermin: {p['earn']}")
    if t.get("a"):
        L.append(f"Analysten-Kursziel Ø {t['a']} (Spanne {t.get('l')}–{t.get('h')}, {t.get('n')} Analysten, Quelle {t.get('src')}), "
                 f"das sind {round((t['a'] / p['price'] - 1) * 100, 1)} % zum Kurs")
    r = (x or {}).get("rec")
    if r:
        L.append(f"Analysten-Empfehlungen ({r.get('period')}): {r.get('strongBuy')} stark kaufen, {r.get('buy')} kaufen, "
                 f"{r.get('hold')} halten, {r.get('sell')} verkaufen, {r.get('strongSell')} stark verkaufen")
    elif (x or {}).get("yrec", {}).get("key"):
        L.append(f"Analysten-Konsens: {x['yrec']['key']} ({x['yrec'].get('n')} Analysten)")
    ins = (x or {}).get("ins")
    if ins and (ins.get("bN") or ins.get("sN")):
        L.append(f"Insider (letzte 90 Tage, Käufe/Verkäufe am offenen Markt): {ins['bN']} Käufe von {ins['bP']} Personen "
                 f"für {round(ins['bV'] / 1e6, 2)} Mio., {ins['sN']} Verkäufe von {ins['sP']} Personen für {round(ins['sV'] / 1e6, 2)} Mio. "
                 "(Verkäufe sind oft geplant/steuerlich bedingt und weniger aussagekräftig als Käufe)")
    sh = (x or {}).get("short")
    if sh and sh.get("pf") is not None:
        L.append(f"Leerverkaufsquote {sh['pf']} % des Streubesitzes, {sh.get('ratio')} Tage zum Eindecken (Stand {sh.get('date')})")
    pc = (x or {}).get("pc")
    if pc and pc.get("vol") is not None:
        L.append(f"Put/Call-Verhältnis (Optionsvolumen) {pc['vol']} – über 1 eher vorsichtige/bärische, unter 0,7 eher optimistische Anleger")
    rd = (x or {}).get("rd")
    if rd and rd.get("m"):
        L.append(f"Reddit-Erwähnungen in 24 h: {rd['m']} (Vortag {rd.get('m24')}), Rang {rd.get('rank')}")
    avs = (x or {}).get("avs")
    if avs and avs.get("n"):
        L.append(f"Nachrichten-Stimmung (Alpha Vantage, {avs['n']} Artikel): {avs['label']}")
    se = SEC.get(tk) or {}
    if se.get("q"):
        L.append(f"Offizielle SEC-Zahlen ({'Jahr' if se.get('per') == 'FY' else 'Quartal'} bis {se.get('end')}): Umsatz {se.get('revYoY')} % zum Vorjahr"
                 + (f" (davor {se['revYoYPrev']} %)" if se.get("revYoYPrev") is not None else "")
                 + f", Gewinn {se.get('niYoY')} %, Free-Cashflow-Marge {se.get('fcfM')} %, Netto-Cash {round((se.get('netCash') or 0) / 1e9, 1)} Mrd. {se.get('cur') or 'USD'}"
                 + (f", Aktienanzahl {se['shYoY']} % zum Vorjahr" if se.get("shYoY") is not None else ""))
    cg = CONG.get(tk)
    if cg and (cg.get("bN") or cg.get("sN")):
        L.append(f"US-Abgeordnete (90 Tage, gemeldet mit bis zu 45 Tagen Verzug): {cg['bN']} Käufe, {cg['sN']} Verkäufe von {len(cg.get('who', []))} Personen")
    z = SCORE.get(tk)
    if z:
        L.append(f"Gesamtscore des Scanners: {z['t']}/100 ({z['lbl']}); Bausteine: " + ", ".join(f"{k} {v}" for k, v in z["parts"].items() if v is not None))
    if MARKET:
        L.append(f"Marktumfeld allgemein: {MARKET.get('label')} – " + "; ".join(f"{i['label']} {i['val']}" for i in MARKET.get("items", [])[:6]))
    news = [n for n in (x or {}).get("news", []) if n.get("de")][:6]
    if news:
        L.append("Aktuelle Schlagzeilen (deutsch, mit Einordnung p/n/o):")
        L += [f"- {datetime.fromtimestamp(n['ts'], timezone.utc):%d.%m.} [{n.get('s', 'o')}] {n['de']}" for n in news]
    return "\n".join(L)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("Kein ANTHROPIC_API_KEY – Einschätzungstexte bleiben unverändert.")
        return
    import anthropic
    P = load("prices.json", {}).get("stocks", {})
    X = load("details.json", {}).get("stocks", {})
    D = {d["tk"]: d for d in load("discover.json", {}).get("items", [])}
    names = {w["tk"]: w.get("name", w["tk"]) for w in load("watchlist.json", {}).get("tickers", [])}
    out = load("analysis.json", {})
    MARKET.update(load("market.json", {}))
    SEC.update(load("sec.json", {}).get("stocks", {}))
    CONG.update(load("congress.json", {}).get("byTk", {}))
    SCORE.update(load("score.json", {}).get("stocks", {}))
    force = os.environ.get("ANALYSIS_FORCE", "").strip() == "1"
    now = datetime.now(timezone.utc)
    todo = []
    for tk, p in list(P.items()) + [(k, {"price": d["price"], "chg": d["chg"], "currency": d.get("cur"), "asOf": d.get("asOf"),
                                          "hi52": d.get("hi52"), "lo52": d.get("lo52"), "vol": d.get("vol"), "val": d.get("val"),
                                          "action": {"label": d.get("label"), "why": d.get("why"), "lvl": d.get("lvl")}})
                                     for k, d in D.items() if k not in P]:
        o = out.get(tk) or {}
        lvl = (p.get("action") or {}).get("lvl")
        per = ((p.get("val") or {}).get("last") or {}).get("period")
        age = (now - datetime.fromisoformat(o["asOf"])).days if o.get("asOf") else 999
        if force or age >= REFRESH_D or o.get("lvl") != lvl or o.get("period") != per:
            todo.append((age, tk, p, lvl, per))
    todo.sort(key=lambda z: -z[0])
    client = anthropic.Anthropic()
    done = fails = 0
    for age, tk, p, lvl, per in todo[:MAX_PER_RUN]:
        if fails >= 3:
            break
        name = names.get(tk) or (D.get(tk) or {}).get("name") or tk
        try:
            resp = client.messages.create(
                model=MODEL, max_tokens=2000,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM, messages=[{"role": "user", "content": facts(tk, name, p, X.get(tk))}])
        except anthropic.AuthenticationError as e:
            print(f"  ✗ API-Key ungültig: {e}")
            break
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            print(f"  ! {tk}: {e}")
            fails += 1
            continue
        if resp.stop_reason == "refusal":
            continue
        try:
            d = json.loads(next(b.text for b in resp.content if b.type == "text"))
        except Exception:  # noqa: BLE001
            continue
        d.update(asOf=now.isoformat(timespec="minutes"), basis=p.get("asOf"), lvl=lvl, period=per, model=MODEL)
        out[tk] = d
        done += 1
        print(f"  ✓ {tk}: {d['fazit'][:90]}…")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Fertig: {done} Einschätzungen neu geschrieben, {len(todo) - done} warten, {len(out)} insgesamt.")


if __name__ == "__main__":
    main()
