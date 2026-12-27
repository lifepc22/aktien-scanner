#!/usr/bin/env python3
"""Aktien-Scanner: Telegram-Eilmeldung bei ganz wichtigen Nachrichten.

Stündlich: holt aktuelle Marktnachrichten und Firmennachrichten zu den
Watchlist-Aktien von Finnhub. Claude Haiku bewertet die neuen Schlagzeilen
streng (1–10); nur echte Marktbeweger (ab 8) gehen als Eilmeldung raus.
Jede Nachricht wird nur einmal gemeldet, dasselbe Thema nur bei einer wirklich neuen Entwicklung
(data/news_state.json).

Umgebungsvariablen: FINNHUB_KEY, ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: NEWS_MIN_SCORE (Standard 8), NEWS_TEST=1 (zeigt Bewertung, sendet die beste Meldung)
"""
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import BERLIN, PAGE, esc, send  # noqa: E402
from update import get_json  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "data", "news_state.json")
WATCHLIST = os.path.join(ROOT, "data", "watchlist.json")
MODEL = "claude-haiku-5-5"
FH = "https://finnhub.io/api/v1/"
MAX_AGE_H = 3          # nur Nachrichten der letzten 3 Stunden
SENT_DAYS = 3          # so lange gilt eine gemeldete Nachricht als bekannt
MAX_CANDIDATES = 120   # Obergrenze pro Lauf (Kosten)

SYSTEM = (
    "Du bist ein strenger Nachrichtenfilter für einen privaten Anleger in Deutschland. "
    "Er hält Tech-, Halbleiter-, KI-, Krypto- und einige europäische Aktien (Watchlist unten). "
    "Bewerte jede Schlagzeile von 1 bis 10 danach, wie stark sie die Märkte oder eine Watchlist-Aktie "
    "kurzfristig bewegen kann. 9–10: außergewöhnlich (z. B. überraschende Zinsentscheidung, Krieg/Anschlag, "
    "Crash/Börsenhandel ausgesetzt, Pleite/Übernahme einer großen Firma, Gewinnwarnung oder massive "
    "Prognoseänderung einer Watchlist-Aktie, Exportverbot für Chips, Hack/Ausfall einer großen Kryptobörse). "
    "8: sehr wichtig (z. B. deutlich überraschende Quartalszahlen einer Watchlist-Aktie, wichtige "
    "Regulierung, Inflationsdaten mit großer Überraschung). Normale Analystenmeinungen, Kursziel-Änderungen, "
    "Werbung, Rückblicke, Ratgeber, Gerüchte ohne Quelle und Wiederholungen bekannter Themen höchstens 5. "
    "Sei streng: an einem normalen Tag erreicht keine oder höchstens eine Meldung 8. "
    "Gib für jede Meldung eine deutsche Kurzfassung (ein Satz, max. 25 Wörter) und in wenigen Wörtern, "
    "welche Aktien oder Märkte betroffen sind. "
    "Setze wiederholung auf true, wenn das Ereignis schon in der Liste der bereits gemeldeten Eilmeldungen steht "
    "oder eine andere Meldung dieser Liste dasselbe Ereignis besser beschreibt – auch bei anderer Quelle, anderem "
    "Wortlaut, Hintergrund oder bloßer Kursreaktion darauf. Setze es auf false, wenn sich die Lage wirklich ändert "
    "(z. B. Gesetz tritt in Kraft, Veto, neue Gegenmaßnahme, deutlich größerer Schaden). Erfinde nichts, was nicht in Schlagzeile/Zusammenfassung steht."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "score": {"type": "integer"},
                    "de": {"type": "string"},
                    "betrifft": {"type": "string"},
                    "wiederholung": {"type": "boolean"},
                },
                "required": ["n", "score", "de", "betrifft", "wiederholung"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def fh(path, **params):
    params["token"] = os.environ["FINNHUB_KEY"].strip()
    return get_json(FH + path + "?" + urllib.parse.urlencode(params))


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if not os.environ.get("FINNHUB_KEY", "").strip() or not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("FINNHUB_KEY oder ANTHROPIC_API_KEY fehlt – keine Nachrichten-Eilmeldungen.")
        return
    test = os.environ.get("NEWS_TEST", "").strip() == "1"
    min_score = int(os.environ.get("NEWS_MIN_SCORE", "") or 8)
    now = datetime.now(timezone.utc)
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:  # noqa: BLE001
        state = {}
    seen = {k: v for k, v in state.get("seen", {}).items()
            if v >= (now - timedelta(days=4)).strftime("%Y-%m-%d")}
    first_run = not seen
    sent = [s for s in state.get("sent", []) if s["d"] >= (now - timedelta(days=SENT_DAYS)).strftime("%Y-%m-%d")]

    with open(WATCHLIST, encoding="utf-8") as f:
        wl = json.load(f)["tickers"]
    wl_txt = ", ".join(f"{x['tk']} ({x.get('name', x['tk'])})" for x in wl)

    news = []
    try:
        for n in fh("news", category="general") or []:
            news.append(dict(n, _tk=""))
    except Exception as e:  # noqa: BLE001
        print(f"  ! Marktnachrichten: {e}")
    day = now.strftime("%Y-%m-%d")
    yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    for item in wl:
        if item.get("yahoo"):   # nicht-US-Werte deckt der kostenlose Zugang nicht ab
            continue
        sym = item.get("finnhub", item["tk"])
        try:
            for n in fh("company-news", symbol=sym, **{"from": yday, "to": day}) or []:
                news.append(dict(n, _tk=item["tk"]))
        except Exception as e:  # noqa: BLE001
            print(f"  ! {sym}: {e}")
        time.sleep(1.05)

    cutoff = (now - timedelta(hours=MAX_AGE_H)).timestamp()
    cand, heads = [], set()
    for n in sorted(news, key=lambda x: -(x.get("datetime") or 0)):
        nid = str(n.get("id") or n.get("url"))
        head = (n.get("headline") or "").strip()
        if not head or (nid in seen and not test) or head.lower() in heads or (n.get("datetime") or 0) < cutoff:
            continue
        heads.add(head.lower())
        cand.append(n)
    cand = cand[:MAX_CANDIDATES]
    print(f"{len(news)} Nachrichten geladen, {len(cand)} neu aus den letzten {MAX_AGE_H} h")

    for n in cand:
        seen[str(n.get("id") or n.get("url"))] = day
    hits = []
    if cand and (not first_run or test):
        import anthropic
        lines = []
        for i, n in enumerate(cand):
            t = datetime.fromtimestamp(n["datetime"], timezone.utc).astimezone(BERLIN).strftime("%H:%M")
            summ = (n.get("summary") or "")[:300].replace("\n", " ")
            lines.append(f"[{i}] {t} {n.get('source', '')}{' · ' + n['_tk'] if n['_tk'] else ''}: {n['headline']} – {summ}")
        try:
            resp = anthropic.Anthropic().messages.create(
                model=MODEL,
                max_tokens=8000,
                output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
                system=SYSTEM + "\n\nWatchlist: " + wl_txt,
                messages=[{"role": "user", "content": "Bereits gemeldete Eilmeldungen:\n"
                           + ("\n".join(f"- {s['d']}: {s['de']}" for s in sent) or "(keine)")
                           + "\n\nBewerte diese Meldungen:\n" + "\n".join(lines)}],
            )
            if resp.stop_reason == "refusal":
                print("  ! Bewertung abgelehnt")
            else:
                data = json.loads(next(b.text for b in resp.content if b.type == "text"))
                for it in data.get("items", []):
                    if 0 <= it["n"] < len(cand):
                        if it["score"] >= 7 or test:
                            print(f"  {it['score']:>2} · {cand[it['n']]['headline'][:100]}")
                        if it["score"] >= min_score and it["wiederholung"] and not test:
                            print("     → Thema schon gemeldet, keine neue Eilmeldung")
                        elif it["score"] >= min_score:
                            hits.append((it, cand[it["n"]]))
                if test and not hits and data.get("items"):
                    best = max(data["items"], key=lambda x: x["score"])
                    if 0 <= best["n"] < len(cand):
                        hits.append((best, cand[best["n"]]))
        except anthropic.APIStatusError as e:
            print(f"  ! KI-Bewertung: {e.status_code} {e}")
        except anthropic.APIConnectionError as e:
            print(f"  ! KI-Bewertung Verbindung: {e}")
    elif first_run and cand:
        print("Erster Lauf: vorhandene Meldungen nur gemerkt, nichts gesendet.")

    hits.sort(key=lambda h: -h[0]["score"])
    if not test:
        sent += [{"d": day, "de": it["de"] or n["headline"]} for it, n in hits[:5]]
    state["seen"], state["sent"] = seen, sent
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)

    if not hits:
        print("Keine ganz wichtige Nachricht – keine Meldung.")
        return
    loc = datetime.now(BERLIN)
    parts = []
    for it, n in hits[:5]:
        tk = n["_tk"]
        link = f' · <a href="{PAGE}#{urllib.parse.quote(tk)}">{esc(tk)}</a>' if tk else ""
        parts.append(f"{'🔴' if it['score'] >= 9 else '🟠'} <b>{esc(it['de'] or n['headline'])}</b>\n"
                     + (f"<i>Betrifft: {esc(it['betrifft'])}</i>" if it["betrifft"] else "") + f"{link}\n"
                     + (f"<i>Wichtigkeit (Test): {it['score']}/10</i>\n" if test else "")
                     +
                     f'<a href="{esc(n.get("url", ""))}">Quelle: {esc(n.get("source") or "Originalmeldung")} ↗</a>')
    head = "🧪 <b>Nachrichten-Eilmeldung (Test)</b>" if test else "📰 <b>EILMELDUNG Nachrichten</b>"
    msg = (f"{head} · {loc:%d.%m. %H:%M} Uhr\n\n" + "\n\n".join(parts)
           + "\n\n<i>Von KI nach Wichtigkeit gefiltert (Claude Haiku), keine Anlageberatung.</i>")
    print(msg)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if token and chat:
        send(token, chat, msg[:4000])
        print("Gesendet.")


if __name__ == "__main__":
    main()
