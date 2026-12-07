#!/usr/bin/env python3
"""Aktien-Scanner: Firmenvorstellung für den Fundamental-Tab.

Was macht die Firma, womit verdient sie ihr Geld, welche Geschäftsbereiche gibt es?
Grundlage: Firmenprofil von Yahoo Finance (kostenlos, über yfinance): Beschreibung, Branche,
Sitz, Mitarbeiter, Webseite. Claude Haiku fasst die englische Beschreibung auf Deutsch zusammen
und nennt die Geschäftsbereiche mit ungefährem Umsatzanteil (aus dem letzten Geschäftsbericht,
soweit bekannt). Firmenprofile ändern sich selten: jede Aktie wird nur alle PROFILE_DAYS Tage
neu geschrieben, pro Lauf höchstens PROFILE_BATCH Werte – das kostet nur Cent-Beträge.

Umgebung: ANTHROPIC_API_KEY (optional: ohne Key nur Stammdaten und englische Beschreibung),
PROFILE_FORCE=1 schreibt alle neu.
Ergebnis: data/profile.json  {tk: {sec, ind, emp, ctry, city, web, src, de: {...}, asOf, model}}
"""
import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "profile.json")
WATCHLIST = os.path.join(ROOT, "data", "watchlist.json")
MODEL = "claude-haiku-5-5"
PROFILE_DAYS = 90
PROFILE_BATCH = int(os.environ.get("PROFILE_BATCH", "20"))

SYSTEM = (
    "Du schreibst für einen privaten Aktien-Scanner eine kurze Firmenvorstellung auf Deutsch, "
    "verständlich für einen Privatanleger ohne Fachjargon. Grundlage ist die mitgelieferte "
    "Firmenbeschreibung von Yahoo Finance; ergänze nur gut gesichertes Allgemeinwissen über die Firma. "
    "Felder: 'was' = was die Firma macht, 2 bis 3 Sätze, höchstens 60 Wörter. "
    "'geld' = womit sie ihr Geld verdient (Geschäftsmodell: wer zahlt wofür, einmalig oder wiederkehrend), "
    "2 bis 3 Sätze, höchstens 60 Wörter. "
    "'segs' = die wichtigsten Geschäftsbereiche oder Umsatzquellen (2 bis 6), je 'n' = kurzer deutscher Name, "
    "'d' = was dazugehört (höchstens 12 Wörter), 'p' = ungefährer Anteil am Jahresumsatz in Prozent laut "
    "letztem dir bekannten Geschäftsbericht als ganze Zahl, oder 0, wenn du dir nicht sicher bist. "
    "Die Anteile sollen zusammen ungefähr 100 ergeben, wenn du sie angibst. "
    "'jahr' = Geschäftsjahr, auf das sich die Anteile beziehen (z. B. '2025'), oder leer. "
    "'kunden' = wichtigste Kunden oder Regionen in einem kurzen Satz, oder leer. "
    "Keine Bewertung der Aktie, keine Kauf- oder Verkaufsempfehlung, kein Markdown."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "was": {"type": "string"},
        "geld": {"type": "string"},
        "segs": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "string"}, "d": {"type": "string"}, "p": {"type": "integer"}},
            "required": ["n", "d", "p"], "additionalProperties": False}},
        "jahr": {"type": "string"},
        "kunden": {"type": "string"},
    },
    "required": ["was", "geld", "segs", "jahr", "kunden"], "additionalProperties": False,
}


def yahoo_profile(ysym):
    try:
        import yfinance as yf
        i = yf.Ticker(ysym).info or {}
    except Exception as e:  # noqa: BLE001
        print(f"  ! Yahoo-Profil {ysym}: {e}")
        return None
    if not i.get("longBusinessSummary"):
        return None
    return {"sec": i.get("sector"), "ind": i.get("industry"), "emp": i.get("fullTimeEmployees"),
            "ctry": i.get("country"), "city": i.get("city"), "web": i.get("website"),
            "src": i["longBusinessSummary"].strip()}


def summarize(client, tk, name, p):
    facts = (f"Firma: {name} ({tk})\nSektor: {p.get('sec')}, Branche: {p.get('ind')}, Sitz: {p.get('city')}, "
             f"{p.get('ctry')}, Mitarbeiter: {p.get('emp')}\nBeschreibung (Yahoo Finance):\n{p['src']}")
    resp = client.messages.create(
        model=MODEL, max_tokens=2000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM, messages=[{"role": "user", "content": facts}])
    if resp.stop_reason == "refusal":
        return None
    d = json.loads(next(b.text for b in resp.content if b.type == "text"))
    d["segs"] = [s for s in d.get("segs", []) if s.get("n")][:6]
    tot = sum(max(0, s.get("p") or 0) for s in d["segs"])
    if not (60 <= tot <= 115):   # unplausible Anteile lieber weglassen
        for s in d["segs"]:
            s["p"] = 0
    return d


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]
    try:
        with open(OUT, encoding="utf-8") as f:
            prof = json.load(f)
    except Exception:  # noqa: BLE001
        prof = {}
    force = os.environ.get("PROFILE_FORCE", "").strip() == "1"
    today = date.today()

    def age(tk):
        a = (prof.get(tk) or {}).get("asOf")
        return (today - date.fromisoformat(a)).days if a else 10 ** 6

    keep = {it["tk"] for it in wl}
    prof = {k: v for k, v in prof.items() if k in keep}
    todo = [it for it in wl if force or age(it["tk"]) >= PROFILE_DAYS
            or (prof.get(it["tk"]) and not prof[it["tk"]].get("de"))]
    todo.sort(key=lambda it: -age(it["tk"]))
    todo = todo if force else todo[:PROFILE_BATCH]

    client = None
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        import anthropic
        client = anthropic.Anthropic()
    new = fails = 0
    for it in todo:
        tk, ysym, name = it["tk"], it.get("yahoo", it["tk"]), it.get("name", it["tk"])
        p = yahoo_profile(ysym)
        if not p:
            fails += 1
            if fails >= 5:
                print("  ! Yahoo antwortet nicht – Abbruch für diesen Lauf.")
                break
            continue
        p["asOf"] = today.isoformat()
        if client:
            try:
                d = summarize(client, tk, name, p)
                if d:
                    p["de"], p["model"] = d, MODEL
            except Exception as e:  # noqa: BLE001
                print(f"  ! KI-Text {tk}: {e}")
        if not p.get("de") and (prof.get(tk) or {}).get("de"):
            p["de"], p["model"] = prof[tk]["de"], prof[tk].get("model")   # alten Text behalten
        prof[tk] = p
        new += 1
        print(f"  ✓ {tk}: {((p.get('de') or {}).get('was') or p['src'])[:90]}…")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(prof, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Fertig: {new} Firmenprofile neu, {len(prof)} insgesamt.")


if __name__ == "__main__":
    main()
