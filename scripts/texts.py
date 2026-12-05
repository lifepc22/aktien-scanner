#!/usr/bin/env python3
"""Aktien-Scanner: kurze KI-Einordnung nach neuen Quartalszahlen (Claude Haiku).

Alle Zahlen kommen fertig berechnet aus data/prices.json (update.py). Die KI fasst
sie nur in 2–3 Sätze. Neu geschrieben wird ein Text nur, wenn es seit dem letzten
Text neue Quartalszahlen gibt – das kostet wenige Cent im Monat.

Umgebungsvariable ANTHROPIC_API_KEY (optional): ohne Key passiert nichts.
Ergebnis: data/texts.json  {ticker: {period, text, asOf, model}}
"""
import json
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRICES = os.path.join(ROOT, "data", "prices.json")
TEXTS = os.path.join(ROOT, "data", "texts.json")
WATCHLIST = os.path.join(ROOT, "data", "watchlist.json")
MODEL = "claude-haiku-5-5"
MAX_NEW = 80  # Sicherheitsgrenze pro Lauf

SYSTEM = (
    "Du schreibst für einen privaten Aktien-Scanner kurze Einordnungen auf Deutsch. "
    "Du bekommst fertig berechnete Kennzahlen. Nutze nur diese Zahlen, erfinde keine weiteren Fakten, "
    "rechne nichts neu. Schreibe 2 bis 3 kurze Sätze, höchstens 60 Wörter, sachlich und verständlich "
    "für einen Privatanleger: Was sagen die letzten Quartalszahlen, ist die Bewertung dafür hoch oder "
    "niedrig, und was ist das größte Risiko oder worauf sollte man achten. Keine Kauf- oder "
    "Verkaufsempfehlung, keine Überschrift, keine Aufzählung, kein Markdown."
)


def facts(tk, name, p):
    v, a = p.get("val") or {}, p.get("action") or {}
    last = v.get("last") or {}
    lines = [f"Aktie: {name} ({tk}), Kurs {p.get('price')} {p.get('currency') or ''}, Tagesänderung {p.get('chg')} %"]
    if p.get("hi52"):
        lines.append(f"Abstand zum 52-Wochen-Hoch: {round((p['price'] / p['hi52'] - 1) * 100, 1)} %")
    if a:
        lines.append(f"Trend-Signal: {a.get('label')} – " + "; ".join(a.get("why") or []))
    if v:
        lines.append(f"Bewertung (Regel): {v.get('label')} – " + "; ".join(v.get("why") or []))
        k = {"KGV": v.get("pe"), "KUV": v.get("ps"), "PEG": v.get("peg"),
             "Umsatzwachstum % (12 Monate)": v.get("revG"), "Gewinnwachstum je Aktie %": v.get("epsG")}
        lines.append("Kennzahlen: " + ", ".join(f"{x} {y}" for x, y in k.items() if y is not None))
    if last:
        lines.append(f"Letztes Quartal (bis {last.get('period')}): Gewinn je Aktie {last.get('actual')} "
                     f"vs. erwartet {last.get('estimate')} ({last.get('surprise')} %), "
                     f"{last.get('beats')} von {last.get('of')} Quartalen über Erwartung")
    if p.get("earn"):
        lines.append(f"Nächster Zahlentermin: {p['earn']}")
    return "\n".join(lines)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("Kein ANTHROPIC_API_KEY – keine KI-Texte (alles andere läuft normal).")
        return
    import anthropic  # erst hier, damit das Skript ohne Paket/Key nicht scheitert

    with open(PRICES, encoding="utf-8") as f:
        stocks = json.load(f).get("stocks", {})
    names = {}
    try:
        with open(WATCHLIST, encoding="utf-8") as f:
            names = {x["tk"]: x.get("name", x["tk"]) for x in json.load(f)["tickers"]}
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(TEXTS, encoding="utf-8") as f:
            texts = json.load(f)
    except Exception:  # noqa: BLE001
        texts = {}
    force = os.environ.get("TEXTS_FORCE", "").strip() == "1"

    client = anthropic.Anthropic()
    new = fails = 0
    for tk, p in stocks.items():
        last = ((p.get("val") or {}).get("last") or {})
        period = last.get("period")
        if not period or (not force and (texts.get(tk) or {}).get("period") == period):
            continue
        if new >= MAX_NEW or fails >= 3:
            break
        try:
            resp = client.messages.create(
                model=MODEL,
                max_tokens=1024,
                output_config={"effort": "low"},
                system=SYSTEM,
                messages=[{"role": "user", "content": facts(tk, names.get(tk, tk), p)}],
            )
        except anthropic.AuthenticationError as e:
            print(f"  ✗ API-Key ungültig: {e}")
            break
        except anthropic.RateLimitError as e:
            print(f"  ! Rate-Limit bei {tk}: {e}")
            fails += 1
            continue
        except anthropic.APIStatusError as e:
            print(f"  ! API-Fehler {e.status_code} bei {tk}: {e}")
            fails += 1
            continue
        except anthropic.APIConnectionError as e:
            print(f"  ! Verbindung bei {tk}: {e}")
            fails += 1
            continue
        if resp.stop_reason == "refusal":
            print(f"  ! {tk}: abgelehnt")
            continue
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            continue
        texts[tk] = {"period": period, "text": text, "asOf": date.today().isoformat(), "model": MODEL}
        new += 1
        print(f"  ✓ {tk}: {text[:90]}…")

    with open(TEXTS, "w", encoding="utf-8") as f:
        json.dump(texts, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Fertig: {new} neue KI-Texte, {len(texts)} insgesamt.")


if __name__ == "__main__":
    main()
