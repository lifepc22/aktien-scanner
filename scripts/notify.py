#!/usr/bin/env python3
"""Aktien-Scanner: kurze Signal-Zusammenfassung per Telegram.

Liest data/signals.json und schickt eine Nachricht – aber nur, wenn es
Setups, Trendbrüche oder Earnings in <= 7 Tagen gibt.

Umgebungsvariablen: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: ONLY_AT_HOUR=8  -> einmal pro Tag senden, beim ersten Lauf zwischen 8 und 12 Uhr Berlin
          (der Zeitplan läuft um 6 und 7 UTC, damit Sommer- und Winterzeit passen)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from datetime import timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:  # noqa: BLE001  (z. B. Windows ohne tzdata): MEZ/MESZ von Hand
    class _Berlin(__import__("datetime").tzinfo):
        def _dst(self, dt):
            y = dt.year
            last_sun = lambda m: max(d for d in range(25, 32) if datetime(y, m, d).weekday() == 6)
            start = datetime(y, 3, last_sun(3), 1)
            end = datetime(y, 10, last_sun(10), 1)
            naive = dt.replace(tzinfo=None) - self._base
            return start <= naive < end
        _base = timedelta(hours=1)
        def utcoffset(self, dt): return timedelta(hours=2 if self._dst(dt) else 1)
        def dst(self, dt): return timedelta(hours=1 if self._dst(dt) else 0)
        def tzname(self, dt): return "MESZ" if self._dst(dt) else "MEZ"
        def fromutc(self, dt):
            off = timedelta(hours=1)
            probe = (dt + off).replace(tzinfo=self)
            return dt + self.utcoffset(probe)
    BERLIN = _Berlin()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = "https://lifepc22.github.io/aktien-scanner/"
CUR = {"USD": "$", "EUR": "€", "GBP": "£", "KRW": "₩", "JPY": "¥", "CHF": "CHF", "HKD": "HK$"}
WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def de(x, nd=2):
    """Zahl im deutschen Format, z. B. 1.234,56"""
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def pct(x, nd=1):
    return ("+" if x >= 0 else "−") + de(abs(x), nd) + " %"


def esc(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def price_txt(p):
    cur = CUR.get(p.get("currency") or "", p.get("currency") or "")
    nd = 0 if p["price"] >= 10000 else 2
    dot = "🟢" if p["chg"] >= 0 else "🔴"
    return f"{de(p['price'], nd)} {cur}  {dot} {pct(p['chg'])}"


SECTIONS = [
    ("danger", "🚨 <b>DRINGEND PRÜFEN</b> <i>– Verkauf / Stop</i>"),
    ("warn", "⚠️ <b>WARNUNGEN</b> <i>– absichern</i>"),
    ("buy", "🚀 <b>CHANCEN</b> <i>– Einstieg prüfen</i>"),
    ("watch", "👀 <b>BEOBACHTEN</b>"),
]
ICON = {"danger": "🚨", "warn": "⚠️", "buy": "🚀", "watch": "👀"}


def tk_link(tk):
    return f'<a href="{PAGE}#{urllib.parse.quote(tk)}"><b>{esc(tk)}</b></a>'


def is_earn(a):
    return any("Quartalszahlen" in w for w in a.get("why", []))


def load_discover():
    try:
        with open(os.path.join(ROOT, "data", "discover.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return {}


def build_messages(data, prices, market, now):
    acts = data.get("actions", [])
    # häufigstes Datum: einzelne Auslandsbörsen (Korea) sind morgens schon einen Tag weiter
    days = Counter(p["asOf"] for p in prices.values() if p.get("asOf"))
    as_of = days.most_common(1)[0][0] if days else ""
    out = [f"📊 <b>Aktien-Scanner</b> · {WD[now.weekday()]} {now:%d.%m.}"]
    if as_of:
        d = datetime.fromisoformat(as_of)
        out.append(f"<i>Schlusskurse vom {WD[d.weekday()]} {d:%d.%m.}</i>")
    if market:
        out.append(" · ".join(f"{k} {pct(v['chg'])}" for k, v in market.items()))
    try:
        with open(os.path.join(ROOT, "data", "market.json"), encoding="utf-8") as f:
            amp = json.load(f)
        red = [i["label"] for i in amp.get("items", []) if i["st"] == "r"]
        out.append(f"{'🟢' if amp['st'] == 'g' else '🟡' if amp['st'] == 'a' else '🔴'} Marktumfeld: <b>{esc(amp['label'])}</b>"
                   + (f" · rot: {esc(', '.join(red))}" if red else ""))
    except Exception:  # noqa: BLE001
        pass
    counts = []
    for lvl, _ in SECTIONS:
        n = sum(a["lvl"] == lvl for a in acts)
        nn = sum(a["lvl"] == lvl and a.get("new") for a in acts)
        if n:
            counts.append(f"{ICON[lvl]} {n}" + (f" ({nn} neu)" if nn else ""))
    exp = sorted(tk for tk, p in prices.items() if (p.get("val") or {}).get("lvl") == "teuer")
    out += [" · ".join(counts)]
    if exp:
        out.append("💰 Teuer bewertet: " + ", ".join(tk_link(tk) for tk in exp))
    out.append("")

    # Ganz oben: die Aktien, bei denen gerade am meisten zusammenpasst, und wohin das Geld fließt
    try:
        with open(os.path.join(ROOT, "data", "score.json"), encoding="utf-8") as f:
            ZZ = json.load(f)
        top = [tk for tk in ZZ.get("top", []) if ZZ["stocks"][tk]["hot"]["h"] >= 2][:5]
        if top:
            out.append("🔥 <b>JETZT INTERESSANT</b> <i>– Score, Ausbruch, Branchen-Geldfluss</i>")
            for tk in top:
                z = ZZ["stocks"][tk]
                tags = " · ".join(t[1] for t in z["hot"]["tags"][:3])
                out.append(f"{'★' * z['hot']['h']} {tk_link(tk)} Score {z['t']} · {esc(tags)}")
            out.append("")
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(os.path.join(ROOT, "data", "sectors.json"), encoding="utf-8") as f:
            SE = json.load(f).get("items", [])
        inn = [x for x in SE if x["score"] >= 12][:3]
        outf = [x for x in reversed(SE) if x["score"] <= -12][:3]
        turn = [x for x in SE if x.get("trend") == "dreht ins Plus"][:2]
        if inn or outf:
            out.append("💸 <b>GELDFLUSS</b>")
            if inn:
                out.append("Zufluss: " + ", ".join(f"{esc(x['n'])} {x['score']:+d}" for x in inn))
            if turn:
                out.append("Dreht ins Plus: " + ", ".join(esc(x["n"]) for x in turn))
            if outf:
                out.append("Abfluss: " + ", ".join(f"{esc(x['n'])} {x['score']:+d}" for x in outf))
            out.append("")
    except Exception:  # noqa: BLE001
        pass

    for lvl, title in SECTIONS:
        items = [a for a in acts if a["lvl"] == lvl]
        if not items:
            continue
        fresh = [a for a in items if a.get("new") or is_earn(a)]
        old = [a for a in items if a not in fresh]
        out.append(title)
        for a in fresh:
            p = prices.get(a["tk"])
            tag = " 🆕" if a.get("new") else ""
            out.append(f"{tk_link(a['tk'])} · {esc(a['name'])}{tag}")
            if p:
                out.append(f"      {price_txt(p)}")
            out.append(f"      {esc(' · '.join(a['why']))}")
            v = (p or {}).get("val") or {}
            if v.get("lvl") == "teuer":
                out.append(f"      💰 <b>Teuer bewertet:</b> {esc((v.get('why') or [''])[0])}")
            if a.get("idea"):
                out.append(f"      👉 <i>{esc(a['idea'])}</i>")
        if old:
            out.append(("Weiterhin: " if fresh else "Unverändert: ") + ", ".join(tk_link(a["tk"]) for a in old))
        out.append("")

    # Neue KI-Einordnungen nach frischen Quartalszahlen
    try:
        with open(os.path.join(ROOT, "data", "texts.json"), encoding="utf-8") as f:
            texts = json.load(f)
    except Exception:  # noqa: BLE001
        texts = {}
    fresh_t = [(tk, t) for tk, t in sorted(texts.items())
               if t.get("asOf") and (now.date() - datetime.fromisoformat(t["asOf"]).date()).days <= 1]
    if fresh_t:
        out.append("📝 <b>NEUE QUARTALSZAHLEN</b> <i>– kurz eingeordnet</i>")
        for tk, t in fresh_t:
            out.append(f"{tk_link(tk)}: {esc(t['text'])}")
        out.append("")

    # Ungewöhnliches Handelsvolumen in der Watchlist
    vols = sorted(((p["vol"]["rvol"], tk, p) for tk, p in prices.items()
                   if (p.get("vol") or {}).get("rvol", 0) >= 2), reverse=True)
    if vols:
        out.append("📊 <b>UNGEWÖHNLICHES VOLUMEN</b> <i>– Tagesvolumen vs. 50-Tage-Schnitt</i>")
        for r, tk, p in vols:
            out.append(f"{tk_link(tk)} {de(r, 1)}× · {price_txt(p)}")
        out.append("")

    # Gesamtscore: beste Werte und größte Veränderungen
    try:
        with open(os.path.join(ROOT, "data", "score.json"), encoding="utf-8") as f:
            Z = json.load(f).get("stocks", {})
    except Exception:  # noqa: BLE001
        Z = {}
    if Z:
        top = sorted(((v["t"], tk) for tk, v in Z.items() if tk in prices), reverse=True)[:5]
        out.append("⭐ <b>GESAMTSCORE TOP 5</b> <i>– Technik, Fundamentaldaten, Analysten, Insider, Stimmung, Markt</i>")
        out.append(", ".join(f"{tk_link(tk)} {t}" for t, tk in top))
        mv = sorted(((v["chg"], tk, v["t"]) for tk, v in Z.items() if v.get("chg") and abs(v["chg"]) >= 7), reverse=True)
        if mv:
            out.append("Stark verändert seit gestern: " + ", ".join(f"{tk_link(tk)} {'+' if c > 0 else ''}{c} → {t}" for c, tk, t in mv[:8]))
        out.append("")
    try:
        with open(os.path.join(ROOT, "data", "congress.json"), encoding="utf-8") as f:
            CG = json.load(f).get("trades", [])
    except Exception:  # noqa: BLE001
        CG = []
    wl_syms = set(prices)
    cbuy = [t for t in CG if t["t"] == "P" and t["tk"] in wl_syms and (now.date() - datetime.fromisoformat(t["filed"]).date()).days <= 3]
    if cbuy:
        out.append("🏛️ <b>US-ABGEORDNETE KAUFEN</b> <i>– neu gemeldet (Geschäft bis zu 45 Tage alt)</i>")
        for t in cbuy[:6]:
            out.append(f"{tk_link(t['tk'])} · {esc(t['who'])} · {de(t['lo'], 0)}–{de(t['hi'], 0)} $ am {t['tx'][8:10]}.{t['tx'][5:7]}.")
        out.append("")

    # Insider-Käufe, Leerverkäufe, Reddit (aus details.json)
    try:
        with open(os.path.join(ROOT, "data", "details.json"), encoding="utf-8") as f:
            X = json.load(f)
    except Exception:  # noqa: BLE001
        X = {}
    st = X.get("stocks", {})
    buys = sorted(((r["ins"]["bV"], tk, r["ins"]) for tk, r in st.items() if tk in prices
                   and (r.get("ins") or {}).get("last") and any(t["c"] == "P" and t.get("d") and
                   (now.date() - datetime.fromisoformat(t["d"]).date()).days <= 14 for t in r["ins"]["last"])), reverse=True)
    if buys:
        out.append("👤 <b>INSIDER-KÄUFE</b> <i>– Vorstände/Großaktionäre kaufen selbst (letzte 14 Tage)</i>")
        for v, tk, ins in buys[:6]:
            out.append(f"{tk_link(tk)} · {ins['bN']} Käufe von {ins['bP']} Personen, zusammen {de(v / 1e6, 2)} Mio. $ (90 Tage)")
        out.append("")
    squeeze = sorted(((r["short"]["pf"], tk) for tk, r in st.items() if tk in prices
                      and ((r.get("short") or {}).get("pf") or 0) >= 15), reverse=True)
    if squeeze:
        out.append("🩳 <b>HOHE LEERVERKAUFSQUOTE</b> <i>– Short-Squeeze möglich, aber auch Warnsignal</i>")
        out.append(", ".join(f"{tk_link(tk)} {de(v, 1)} %" for v, tk in squeeze[:8]))
        out.append("")
    hot = [h for h in (X.get("reddit") or {}).get("hot", [])][:6]
    if hot:
        out.append("💬 <b>REDDIT-HYPE</b> <i>– Erwähnungen 24 h vs. Vortag</i>")
        out.append(", ".join(f"{tk_link(h['tk']) if h['tk'] in prices else esc(h['tk'])} {h['m']} ({h['m24']})" for h in hot))
        out.append("")

    # Neu entdeckt im Nasdaq 100 (nicht in der Watchlist)
    disc = load_discover()
    new_d = [d for d in disc.get("items", []) if d.get("new")]
    if new_d:
        out.append("🔎 <b>NEU ENTDECKT</b> <i>– Nasdaq 100, nicht in deiner Watchlist</i>")
        for d in new_d:
            cur = CUR.get(d.get("cur") or "", d.get("cur") or "")
            out.append(f"{tk_link(d['tk'])} · {esc(d['name'])}")
            out.append(f"      {de(d['price'])} {cur}  {'🟢' if d['chg'] >= 0 else '🔴'} {pct(d['chg'])}")
            out.append(f"      {esc(' · '.join(d['why']))}")
            if (d.get("val") or {}).get("lvl") == "teuer":
                out.append("      💰 <b>Teuer bewertet</b>")
        rest = [d["tk"] for d in disc.get("items", []) if not d.get("new")]
        if rest:
            out.append("Weiterhin auffällig: " + ", ".join(tk_link(t) for t in rest))
        out.append("")

    out.append(f'👉 <a href="{PAGE}">Scanner öffnen</a>')
    out.append("<i>Regelbasierte Signale aus Kursdaten, keine Anlageberatung.</i>")

    # Telegram erlaubt max. 4096 Zeichen pro Nachricht -> an Abschnittsgrenzen teilen
    msgs, cur = [], ""
    for ln in out:
        if len(cur) + len(ln) + 1 > 3900:
            msgs.append(cur.rstrip())
            cur = ""
        cur += ln + "\n"
    if cur.strip():
        msgs.append(cur.rstrip())
    return msgs


def send(token, chat, text):
    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    for i in range(4):   # kurze Netzaussetzer (z. B. "Connection reset") nicht gleich als Fehler werten
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.load(r)
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if e.code in (429, 500, 502, 503, 504) and i < 3:
                print(f"Telegram {e.code} – neuer Versuch in {5 * (i + 1)} s")
                time.sleep(5 * (i + 1))
                continue
            hint = ""
            if "chat not found" in detail:
                hint = ("\nTipp: TELEGRAM_CHAT_ID prüfen (nur die Zahl, bei Gruppen mit Minus) "
                        "und dem Bot vorher einmal selbst eine Nachricht schreiben.")
            sys.exit(f"Telegram-Fehler {e.code}: {detail}{hint}")
        except (urllib.error.URLError, OSError) as e:
            if i == 3:
                sys.exit(f"Telegram nicht erreichbar (4 Versuche): {e}")
            print(f"Telegram-Versuch {i + 1} fehlgeschlagen ({e}) – neuer Versuch in {5 * (i + 1)} s")
            time.sleep(5 * (i + 1))
    if not res.get("ok"):
        sys.exit(f"Telegram-Fehler: {res}")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    now = datetime.now(BERLIN)
    only = os.environ.get("ONLY_AT_HOUR", "").strip()
    state_file = os.path.join(ROOT, "data", "telegram_state.json")
    if only:
        # GitHub startet geplante Läufe oft verspätet oder gar nicht. Darum gibt es mehrere
        # Startzeiten: gesendet wird einmal pro Tag, beim ersten Lauf ab 8 Uhr (bis 12 Uhr).
        if not int(only) <= now.hour < int(only) + 4:
            print(f"Berlin {now:%H:%M} – außerhalb {only}–{int(only) + 4} Uhr, nichts zu tun.")
            return
        try:
            with open(state_file, encoding="utf-8") as f:
                if json.load(f).get("last") == now.strftime("%Y-%m-%d"):
                    print("Heute schon erledigt – nichts zu tun.")
                    return
        except Exception:  # noqa: BLE001
            pass

    def mark_done():
        # erst nach erfolgreichem Senden merken – sonst holt der nächste Lauf es nach
        if only:
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"last": now.strftime("%Y-%m-%d"), "at": now.strftime("%H:%M")}, f)

    with open(os.path.join(ROOT, "data", "signals.json"), encoding="utf-8") as f:
        data = json.load(f)
    prices, market = {}, {}
    pp = os.path.join(ROOT, "data", "prices.json")
    if os.path.exists(pp):
        with open(pp, encoding="utf-8") as f:
            pj = json.load(f)
        prices, market = pj.get("stocks", {}), pj.get("market", {})

    acts = data.get("actions", [])
    relevant = [a for a in acts if a["lvl"] in ("danger", "warn", "buy") and (a.get("new") or is_earn(a))]
    try:
        with open(os.path.join(ROOT, "data", "texts.json"), encoding="utf-8") as f:
            if any((now.date() - datetime.fromisoformat(t["asOf"]).date()).days <= 1 for t in json.load(f).values()):
                relevant.append("texte")
    except Exception:  # noqa: BLE001
        pass
    if any(d.get("new") for d in load_discover().get("items", [])):
        relevant.append("entdeckt")
    if any((p.get("vol") or {}).get("rvol", 0) >= 2 for p in prices.values()):
        relevant.append("volumen")
    if not relevant and only:
        print("Nichts Neues (keine neuen Warnungen/Chancen, keine Earnings) – keine Nachricht.")
        mark_done()
        return

    msgs = build_messages(data, prices, market, now)
    for m in msgs:
        print(m + "\n-----")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("\nTELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID fehlen – nicht gesendet.")
        return
    for m in msgs:
        send(token, chat, m)
    mark_done()
    print(f"\nGesendet ({len(msgs)} Nachricht(en)).")


if __name__ == "__main__":
    main()
