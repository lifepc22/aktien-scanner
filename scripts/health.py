#!/usr/bin/env python3
"""Aktien-Scanner: Gesundheitscheck – sind alle Daten aktuell und laufen alle Abläufe?

Prüft Kurse (je Aktie), Signale, Bewertung, Nasdaq-Entdecker, News, Analystendaten
und ob die GitHub-Abläufe pünktlich gelaufen sind. Ergebnis: data/health.json (die
Webseite zeigt es an). Bei Problemen kommt eine Telegram-Warnung – pro Problem höchstens
einmal am Tag, und eine Entwarnung, sobald wieder alles stimmt.

Umgebung: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GITHUB_TOKEN, GITHUB_REPOSITORY (in Actions automatisch)
Optional: HEALTH_TEST=1 -> Bericht immer senden.
"""
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import BERLIN, PAGE, esc, send  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "health.json")


def load(name):
    try:
        with open(os.path.join(DATA, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def prev_bday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def expected_close(now):
    """Letzter Handelstag, dessen Schlusskurs inzwischen da sein sollte (Update läuft werktags 23:40 Uhr)."""
    d = now.date()
    if d.weekday() < 5 and (now.hour, now.minute) >= (23, 55):
        return d
    return prev_bday(d)


def hours_since(iso, now):
    if not iso:
        return None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (now - t).total_seconds() / 3600


def gh_last_success(wf):
    tok, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "lifepc22/aktien-scanner")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status=success&per_page=1",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "aktien-scanner",
                 **({"Authorization": f"Bearer {tok}"} if tok else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        runs = json.load(r).get("workflow_runs") or []
    return runs[0]["updated_at"] if runs else None


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now_u = datetime.now(timezone.utc)
    now = now_u.astimezone(BERLIN)
    exp = expected_close(now)
    allow = prev_bday(exp)          # einen Handelstag Puffer (Feiertage, Auslandsbörsen)
    items = []

    def add(area, status, text, as_of=None):
        items.append({"area": area, "status": status, "text": text, "asOf": as_of})

    # --- Kurse je Aktie ---
    P = load("prices.json") or {}
    stocks = P.get("stocks", {})
    wl = (load("watchlist.json") or {}).get("tickers", [])
    if not stocks:
        add("Kurse", "bad", "prices.json fehlt oder ist leer")
    else:
        latest = max(p.get("asOf", "") for p in stocks.values())
        old = sorted(tk for tk, p in stocks.items() if p.get("asOf", "") < allow.isoformat())
        missing = sorted(x["tk"] for x in wl if x["tk"] not in stocks)
        if latest < allow.isoformat():
            add("Kurse", "bad", f"Letzter Schlusskurs vom {latest} – erwartet {exp.isoformat()}", latest)
        elif old or missing:
            add("Kurse", "warn", "Veraltet: " + ", ".join(old + [f"{t} (fehlt)" for t in missing]), latest)
        else:
            add("Kurse", "ok", f"Alle {len(stocks)} Werte mit Schlusskurs vom {latest}", latest)
        # Bewertung / Fundamentaldaten
        vals = [p.get("val") for p in stocks.values() if p.get("val")]
        vold = [tk for tk, p in stocks.items() if p.get("val") and p["val"].get("asOf", "") < (now.date() - timedelta(days=4)).isoformat()]
        if not vals:
            add("Bewertung & Fundamentaldaten", "bad", "Keine Finnhub-Daten (FINNHUB_KEY?)")
        elif vold:
            add("Bewertung & Fundamentaldaten", "warn", "Älter als 4 Tage: " + ", ".join(sorted(vold)))
        else:
            add("Bewertung & Fundamentaldaten", "ok", f"{len(vals)} Werte aktuell (Finnhub, nur US-Börsen)",
                max(v.get("asOf", "") for v in vals))
    S = load("signals.json") or {}
    if S.get("failed"):
        add("Signale", "warn", "Kurse nicht geladen für: " + ", ".join(S["failed"]))
    elif S:
        h = hours_since(S.get("updated"), now_u)
        add("Signale", "ok" if h is not None and h < 80 else "warn", f"Signale vom {S.get('updated', '?')[:10]}", S.get("updated"))

    # --- Nasdaq-Entdecker ---
    D = load("discover.json")
    if not D:
        add("Nasdaq-Entdecker", "warn", "Noch kein Scan vorhanden")
    else:
        h = hours_since(D.get("updated"), now_u)
        ok = D.get("updated", "")[:10] >= exp.isoformat() or (h is not None and h < 30)
        add("Nasdaq-Entdecker", "ok" if ok else "warn", f"Scan vom {D.get('updated', '?')[:16].replace('T', ' ')} UTC", D.get("updated"))

    # --- News & Analysten ---
    X = load("details.json")
    if not X:
        add("News & Analysten", "bad", "details.json fehlt – News/Kursziele zeigen alte Daten")
    else:
        h = hours_since(X.get("updated"), now_u)
        st = X.get("stocks", {})
        no_news = sorted(tk for tk in stocks if not (st.get(tk) or {}).get("news"))
        if h is None or h > 10:
            add("News", "bad", f"News seit {h:.0f} h nicht aktualisiert" if h else "News nie aktualisiert", X.get("updated"))
        elif len(no_news) > len(stocks) // 4:
            add("News", "warn", f"Keine aktuellen News für {len(no_news)} Werte: " + ", ".join(no_news[:15]), X.get("updated"))
        else:
            add("News", "ok", f"Aktualisiert vor {h:.1f} h" + (f", ohne News: {', '.join(no_news)}" if no_news else ""), X.get("updated"))
        today = now_u.date().isoformat()
        tg = [tk for tk in stocks if ((st.get(tk) or {}).get("tgt") or {}).get("asOf") == today]
        tmiss = sorted(tk for tk in stocks if tk not in tg)
        if not tg:
            add("Kursziele", "bad", "Heute keine Kursziele geladen (Yahoo und Alpha Vantage ausgefallen?)")
        elif len(tmiss) > len(stocks) // 5:
            add("Kursziele", "warn", f"Ohne aktuelles Kursziel ({len(tmiss)}): " + ", ".join(tmiss[:15]))
        else:
            src = {((st.get(tk) or {}).get("tgt") or {}).get("src") for tk in tg}
            add("Kursziele", "ok", f"{len(tg)} Werte aktuell ({', '.join(sorted(x for x in src if x))})"
                + (f", ohne: {', '.join(tmiss)}" if tmiss else ""), today)
        recs = [r["rec"] for r in st.values() if r.get("rec")]
        rold = [r for r in recs if r.get("asOf", "") < (now.date() - timedelta(days=3)).isoformat()]
        if not recs:
            add("Analysten", "warn", "Keine Analysten-Empfehlungen (FINNHUB_KEY?)")
        elif rold:
            add("Analysten", "warn", f"{len(rold)} Empfehlungen älter als 3 Tage")
        else:
            add("Analysten", "ok", f"Empfehlungen für {len(recs)} US-Werte (Finnhub), übrige über Yahoo",
                max(r.get("asOf", "") for r in recs))

    # --- Abläufe (GitHub Actions) ---
    checks = [("alert.yml", "Eilmeldungen (alle 30 Min.)", 1.5)]
    if now.weekday() < 5 or now.weekday() == 5 and now.hour < 12:
        checks.append(("update.yml", "Kursdaten (werktags 23:40)", 28 if now.weekday() not in (0, 5) else 76))
    if 1 <= now.weekday() <= 5 and now.hour >= 9:
        checks.append(("telegram.yml", "Telegram-Bericht (Di–Sa 8:05)", (now.hour - 7) + 0.5))
    for wf, label, max_h in checks:
        try:
            last = gh_last_success(wf)
            h = hours_since(last, now_u)
            if h is None or h > max_h:
                add(f"Ablauf: {label}", "bad", f"Letzter erfolgreicher Lauf vor {h:.1f} h" if h else "Noch nie erfolgreich", last)
            else:
                add(f"Ablauf: {label}", "ok", f"Zuletzt vor {h:.1f} h", last)
        except Exception as e:  # noqa: BLE001
            add(f"Ablauf: {label}", "warn", f"Nicht prüfbar: {e}")

    # --- Ergebnis ---
    bad = [i for i in items if i["status"] != "ok"]
    prev = load("health.json") or {}
    sent = {k: v for k, v in (prev.get("sent") or {}).items() if v == now.date().isoformat()}
    new_bad = [i for i in bad if i["area"] not in sent]
    recovered = bool(prev.get("bad")) and not bad
    for i in items:
        print(f"  {'✓' if i['status'] == 'ok' else '⚠' if i['status'] == 'warn' else '✗'} {i['area']}: {i['text']}")
    test = os.environ.get("HEALTH_TEST", "").strip() == "1"
    msg = None
    if new_bad or test:
        lines = [f"{'🔴' if i['status'] == 'bad' else '🟠'} <b>{esc(i['area'])}</b>: {esc(i['text'])}" for i in bad]
        msg = (f"🩺 <b>Scanner-Check</b> · {now:%d.%m. %H:%M} Uhr\n\n"
               + ("\n".join(lines) if lines else "✅ Alle Daten aktuell, alle Abläufe pünktlich.")
               + f"\n\n👉 <a href=\"{PAGE}\">Scanner öffnen</a>")
        for i in new_bad:
            sent[i["area"]] = now.date().isoformat()
    elif recovered:
        msg = f"✅ <b>Scanner-Check</b> · {now:%d.%m. %H:%M} Uhr\nAlles wieder aktuell, alle Abläufe pünktlich."
    out = {"checked": now_u.isoformat(timespec="minutes"), "ok": not bad, "bad": len(bad), "items": items, "sent": sent}
    # Datei nur schreiben, wenn sich etwas geändert hat oder sie älter als 6 h ist (spart Commits)
    same = prev and [(i["area"], i["status"], i["text"]) for i in prev.get("items", [])] == \
        [(i["area"], i["status"], i["text"]) for i in items] and prev.get("sent") == sent
    if not same or (hours_since(prev.get("checked"), now_u) or 99) > 6:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    if msg:
        print(msg)
        token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if token and chat:
            send(token, chat, msg[:4000])
            print("Gesendet.")


if __name__ == "__main__":
    main()
