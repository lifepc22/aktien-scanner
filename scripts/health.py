#!/usr/bin/env python3
"""Aktien-Scanner: Gesundheitscheck – sind alle Daten aktuell und laufen alle Abläufe?

Prüft Kurse (je Aktie), Signale, Bewertung, Nasdaq-Entdecker, News, Analystendaten
und ob die GitHub-Abläufe pünktlich gelaufen sind. Ergebnis: data/health.json (die
Webseite zeigt es an). Bei Problemen kommt eine Telegram-Warnung – 🔴 höchstens einmal am Tag,
🟠 nur einmal bis zur Entwarnung (oder wenn weitere Werte betroffen sind).

Umgebung: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GITHUB_TOKEN, GITHUB_REPOSITORY (in Actions automatisch)
Optional: HEALTH_TEST=1 -> Bericht immer senden.
"""
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from boerse import exchange, last_open, prev_open  # noqa: E402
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


def expected_close(now, ex="US"):
    """Letzter Handelstag der Börse, dessen Schlusskurs inzwischen da sein sollte (Update läuft werktags 23:40 Uhr)."""
    d = now.date()
    return last_open(d if (now.hour, now.minute) >= (23, 55) else d - timedelta(days=1), ex)


def oldest_ok(now, ex):
    """Ältester Schlusskurs, der noch in Ordnung ist."""
    exp = expected_close(now, ex)
    if ex is None:                       # Börse ohne hinterlegte Feiertage (z. B. Korea): eine Woche Spielraum
        return exp - timedelta(days=7)
    # bis 3 Uhr darf der Abend-Lauf noch ausstehen, danach muss der letzte Handelstag da sein
    return prev_open(exp, ex) if now.hour < 3 or (now.hour, now.minute) >= (23, 55) else exp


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
    allow = oldest_ok(now, "US")
    items = []

    names = {}       # Bereich -> einzeln betroffene Werte (kommt einer dazu, wird neu gewarnt)

    def add(area, status, text, as_of=None, what=()):
        items.append({"area": area, "status": status, "text": text, "asOf": as_of})
        names[area] = sorted(what)

    # --- Kurse je Aktie ---
    P = load("prices.json") or {}
    stocks = P.get("stocks", {})
    wl = (load("watchlist.json") or {}).get("tickers", [])
    if not stocks:
        add("Kurse", "bad", "prices.json fehlt oder ist leer")
    else:
        latest = max(p.get("asOf", "") for p in stocks.values())
        ex = {x["tk"]: exchange(x.get("yahoo", x["tk"])) for x in wl}
        old = sorted(tk for tk, p in stocks.items() if p.get("asOf", "") < oldest_ok(now, ex.get(tk, "US")).isoformat())
        missing = sorted(x["tk"] for x in wl if x["tk"] not in stocks)
        if latest < allow.isoformat():
            add("Kurse", "bad", f"Letzter Schlusskurs vom {latest} – erwartet {exp.isoformat()}", latest)
        elif old or missing:
            add("Kurse", "warn", "Veraltet: " + ", ".join(old + [f"{t} (fehlt)" for t in missing]), latest,
                what=old + missing)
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
        st = X.get("stocks", {})
        us = {x["tk"] for x in wl if not x.get("yahoo")}
        # Rotation: jede Aktie sollte spätestens alle ~3 h frisch sein -> ältester Stand zählt
        ats = {tk: hours_since((st.get(tk) or {}).get("at") or (st.get(tk) or {}).get("newsAsOf"), now_u) for tk in stocks}
        oldest = max((v for v in ats.values() if v is not None), default=None)
        late = sorted(tk for tk, v in ats.items() if v is None or v > 8)
        no_news = sorted(tk for tk in stocks if not (st.get(tk) or {}).get("news"))
        if oldest is None or len(late) > len(stocks) // 2:
            add("News", "bad", f"News seit über 8 h nicht abgerufen für {len(late)} Werte", X.get("updated"))
        elif late:
            add("News", "warn", f"Länger als 8 h ohne Abruf: " + ", ".join(late[:15]), X.get("updated"))
        elif len(no_news) > len(stocks) // 4:
            add("News", "warn", f"Keine aktuellen News für {len(no_news)} Werte: " + ", ".join(no_news[:15]), X.get("updated"))
        else:
            add("News", "ok", f"Jede Aktie zuletzt vor höchstens {oldest:.1f} h abgerufen (Yahoo, Finnhub, Alpha Vantage)"
                + (f", ohne News: {', '.join(no_news)}" if no_news else ""), X.get("updated"))
        today = now_u.date().isoformat()
        yday = (now_u.date() - timedelta(days=1)).isoformat()
        tg = [tk for tk in stocks if (((st.get(tk) or {}).get("tgt") or {}).get("asOf") or "") >= yday]
        tmiss = sorted(tk for tk in stocks if tk not in tg)
        if not tg:
            add("Kursziele", "bad", "Seit gestern keine Kursziele geladen (Yahoo ausgefallen?)")
        elif len(tmiss) > len(stocks) // 5:
            add("Kursziele", "warn", f"Ohne aktuelles Kursziel ({len(tmiss)}): " + ", ".join(tmiss[:15]))
        else:
            src = {((st.get(tk) or {}).get("tgt") or {}).get("src") for tk in tg}
            add("Kursziele", "ok", f"{len(tg)} Werte aktuell ({', '.join(sorted(x for x in src if x))})"
                + (f", ohne: {', '.join(tmiss)}" if tmiss else ""), today)

        def fresh(area, keyname, pool, label, max_d=2, min_share=0.6):
            have = [tk for tk in pool if (((st.get(tk) or {}).get(keyname) or {}).get("asOf") or "")[:10]
                    >= (now_u.date() - timedelta(days=max_d)).isoformat()]
            if not pool:
                return
            if not have:
                add(area, "bad", f"Keine aktuellen Daten ({label})")
            elif len(have) < len(pool) * min_share:
                add(area, "warn", f"Nur {len(have)} von {len(pool)} Werten aktuell ({label})")
            else:
                add(area, "ok", f"{len(have)} von {len(pool)} Werten aktuell ({label})", today)
        pool_us = [tk for tk in stocks if tk in us]
        fresh("Insider-Käufe/-Verkäufe", "ins", pool_us, "Finnhub / SEC, nur US")
        fresh("Leerverkaufsquote", "short", list(stocks), "Yahoo", min_share=0.5)
        fresh("Put/Call-Verhältnis", "pc", pool_us, "Yahoo-Optionsdaten, nur US", min_share=0.5)
        R = X.get("reddit") or {}
        rh = hours_since(R.get("asOf"), now_u)
        add("Reddit-Stimmung", "ok" if rh is not None and rh < 3 else "warn",
            f"Abgerufen vor {rh:.1f} h, {R.get('n', 0)} Aktien erwähnt (ApeWisdom)" if rh is not None else "Noch nie abgerufen",
            R.get("asOf"))
        av = X.get("av") or {}
        if av.get("key"):
            prem = av.get("premium") or []
            if "NEWS_SENTIMENT" in prem and "OVERVIEW" in prem:
                add("Alpha Vantage", "ok", "Schlüssel aktiv, aber Kursziele und Nachrichten-Stimmung sind dort nur im Bezahl-Zugang – "
                    "kein Problem, Yahoo und Finnhub decken alles ab", av.get("last"))
            else:
                add("Alpha Vantage", "ok", f"{av.get('used', 0)} von 22 Abrufen heute"
                    + (f" · nur Bezahl-Zugang: {', '.join(prem)}" if prem else "")
                    + (f" · {av['msg']}" if av.get("msg") and "Bezahl" not in av.get("msg", "") else ""), av.get("last"))
        recs = [r["rec"] for r in st.values() if r.get("rec")]
        rold = [r for r in recs if r.get("asOf", "") < (now.date() - timedelta(days=3)).isoformat()]
        if not recs:
            add("Analysten", "warn", "Keine Analysten-Empfehlungen (FINNHUB_KEY?)")
        elif rold:
            add("Analysten", "warn", f"{len(rold)} Empfehlungen älter als 3 Tage")
        else:
            add("Analysten", "ok", f"Empfehlungen für {len(recs)} US-Werte (Finnhub), übrige über Yahoo",
                max(r.get("asOf", "") for r in recs))

    # --- SEC, Abgeordnete, Gesamtscore ---
    SE = load("sec.json")
    us_wl = [x["tk"] for x in wl if not x.get("yahoo")]
    if not SE:
        add("SEC-Quartalszahlen", "warn", "Noch nicht geladen")
    else:
        lim = (now_u.date() - timedelta(days=2)).isoformat()
        ok_ = [tk for tk in us_wl if ((SE.get("stocks") or {}).get(tk) or {}).get("asOf", "") >= lim]
        errs = [tk for tk in us_wl if ((SE.get("stocks") or {}).get(tk) or {}).get("err")]
        add("SEC-Quartalszahlen", "ok" if len(ok_) >= len(us_wl) * 0.8 else "warn",
            f"{len(ok_)} von {len(us_wl)} US-Werten in den letzten 2 Tagen geprüft" + (f", ohne SEC-Zahlen: {', '.join(errs)}" if errs else ""),
            SE.get("updated"))
    CG = load("congress.json")
    if not CG:
        add("US-Abgeordnete", "warn", "Noch nicht geladen")
    else:
        h = hours_since(CG.get("indexAt"), now_u)
        left = (CG.get("read") or {}).get("left", 0)
        add("US-Abgeordnete", "ok" if h is not None and h < 8 else "warn",
            (f"Meldungsliste vor {h:.1f} h geprüft" if h is not None else "Meldungsliste nie geprüft")
            + f", {len(CG.get('trades', []))} Geschäfte (180 T.)" + (f", {left} Meldungen in der Warteschlange" if left else ""),
            CG.get("updated"))
    Z = load("score.json")
    if not Z:
        add("Gesamtscore", "warn", "Noch nicht berechnet")
    else:
        h = hours_since(Z.get("updated"), now_u)
        add("Gesamtscore", "ok" if h is not None and h < 2 else "warn",
            f"Für {len(Z.get('stocks', {}))} Werte, berechnet vor {h:.1f} h" if h is not None else "nie berechnet", Z.get("updated"))

    # --- Marktumfeld ---
    M = load("market.json")
    if not M:
        add("Marktumfeld", "warn", "Noch keine Marktampel berechnet")
    else:
        h = hours_since(M.get("updated"), now_u)
        lim = {"vix": 4, "spx": 4, "ndx": 4, "y10": 4, "curve": 7, "hy": 7, "fed": 7, "claims": 14, "unrate": 70, "cpi": 75}
        stale = [i["label"] for i in M.get("items", []) if i.get("stale") or
                 (now_u.date() - date.fromisoformat(i["asOf"][:10])).days > lim.get(i["k"], 7)]
        if h is None or h > 3:
            add("Marktumfeld", "warn", f"Ampel seit {h:.0f} h nicht berechnet" if h else "Ampel nie berechnet", M.get("updated"))
        elif stale:
            add("Marktumfeld", "warn", "Veraltete Indikatoren: " + ", ".join(stale), M.get("updated"), what=stale)
        else:
            add("Marktumfeld", "ok", f"{M.get('label')} · {len(M.get('items', []))} Indikatoren aktuell (Yahoo, FRED u. a.)", M.get("updated"))

    # --- Abläufe (GitHub Actions) ---
    checks = [("alert.yml", "Eilmeldungen (alle 30 Min.)", 1.5)]
    if now.weekday() < 5 or now.weekday() == 5 and now.hour < 12:
        checks.append(("update.yml", "Kursdaten (werktags 23:40)", 28 if now.weekday() not in (0, 5) else 76))
    # Morgen-Bericht: zählt nur, ob er heute wirklich verschickt (oder mangels Neuigkeiten
    # bewusst ausgelassen) wurde – ein Lauf, der nur "außerhalb 8–12 Uhr" meldet, reicht nicht.
    if 1 <= now.weekday() <= 5 and now.hour >= 9:
        ts = load("telegram_state.json") or {}
        if ts.get("last") == now.date().isoformat():
            add("Ablauf: Telegram-Bericht (Di–Sa ab 8 Uhr)", "ok", f"Heute {ts.get('at', '')} Uhr erledigt", ts.get("last"))
        else:
            add("Ablauf: Telegram-Bericht (Di–Sa ab 8 Uhr)", "bad",
                f"Heute noch nicht verschickt (zuletzt {ts.get('last') or 'nie'})", ts.get("last"))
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
    today_s = now.date().isoformat()
    bad_areas = {i["area"] for i in bad}
    # sent: Bereich -> {"d": Tag der letzten Warnung, "what": gemeldete Werte}; ältere Dateien enthalten nur den Tag
    sent = {k: v if isinstance(v, dict) else {"d": v, "what": names.get(k, [])} for k, v in (prev.get("sent") or {}).items()}
    sent = {k: v for k, v in sent.items() if k in bad_areas or v["d"] == today_s}

    def is_new(i):
        """🔴 täglich, 🟠 nur einmal bis zur Entwarnung – oder wenn weitere Werte betroffen sind."""
        s = sent.get(i["area"])
        return not s or (i["status"] == "bad" and s["d"] != today_s) or bool(set(names[i["area"]]) - set(s["what"]))

    new_bad = [i for i in bad if is_new(i)]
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
            sent[i["area"]] = {"d": today_s, "what": sorted({*names[i["area"]], *(sent.get(i["area"]) or {}).get("what", [])})}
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
