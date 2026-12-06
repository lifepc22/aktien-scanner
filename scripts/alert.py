#!/usr/bin/env python3
"""Aktien-Scanner: Telegram-Eilmeldung bei extremen Marktbewegungen.

Läuft stündlich (GitHub Actions). Prüft Bitcoin, Nasdaq 100, S&P 500, DAX, VIX
und die Watchlist-Aktien gegen feste Schwellen. Jede Schwelle wird pro Tag nur
einmal gemeldet; wird es schlimmer (nächste Stufe), kommt eine neue Meldung.
Nachts (23–7 Uhr Berlin) nur ab Stufe 2, damit kleinere Ausschläge nicht wecken.

Umgebungsvariablen: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: ALERT_TEST=1 -> sendet eine Testmeldung mit dem aktuellen Stand.
Regelbasiert, keine Anlageberatung.
"""
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import BERLIN, PAGE, de, esc, pct, send  # noqa: E402
from update import get_json  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "data", "alert_state.json")
WATCHLIST = os.path.join(ROOT, "data", "watchlist.json")

# Schwellen: (Symbol, Name, Absturz ab %, Anstieg ab %, Stufenabstand %)
INDEX_RULES = [
    ("^NDX", "Nasdaq 100", -2.5, 3.0, 1.5),
    ("^GSPC", "S&P 500", -2.0, 2.5, 1.5),
    ("^GDAXI", "DAX", -2.5, 3.0, 1.5),
]
BTC = ("BTC-USD", "Bitcoin", -7.0, 10.0, 5.0)   # Veränderung über 24 Stunden
BTC_1H = -4.0                                   # Absturz innerhalb einer Stunde
VIX_LEVELS = [30, 40, 50]                       # Angstbarometer
VIX_JUMP = 30.0                                 # VIX steigt an einem Tag um mehr als 30 %
STOCK_DOWN, STOCK_UP, STOCK_STEP = -10.0, 15.0, 5.0
VOL_ALERT = 3.0        # Handelsvolumen: hochgerechnet mindestens 3x des 50-Tage-Schnitts ...
VOL_MIN_DONE = 0.25    # ... und schon mindestens 25 % der Handelszeit vorbei
VOL_MIN_REAL = 1.5     # ... und tatsächlich schon 1,5x eines normalen ganzen Tages gehandelt
PRICES = os.path.join(ROOT, "data", "prices.json")
DISCOVER = os.path.join(ROOT, "data", "discover.json")


def volume_today(meta, avg):
    """(bisheriges Tagesvolumen / Schnitt, hochgerechnet / Schnitt, Anteil der Handelszeit) oder None."""
    vol = meta.get("regularMarketVolume")
    per = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    start, end = per.get("start"), per.get("end")
    if not vol or not avg or not start or not end or end <= start:
        return None
    if time.time() - start > 16 * 3600:   # Handelstag von gestern – nicht noch einmal melden
        return None
    done = (min(time.time(), end) - start) / (end - start)
    if done <= 0:
        return None
    return vol / avg, vol / avg / done, done


def quote(sym, rng="1d", interval="5m"):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym)
           + f"?range={rng}&interval={interval}")
    res = get_json(url)["chart"]["result"][0]
    meta = res.get("meta", {})
    closes = [c for c in (res["indicators"]["quote"][0].get("close") or []) if c is not None]
    return meta, closes


def tier(chg, down, up, step):
    """0 = nichts, 1 = Schwelle erreicht, 2/3... = jeweils eine Stufe schlimmer."""
    if chg <= down:
        return -(1 + int((down - chg) // step))
    if chg >= up:
        return 1 + int((chg - up) // step)
    return 0


def market_open(now):
    return now.weekday() < 5 and 8 <= now.hour < 23


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(BERLIN)
    today = now.strftime("%Y-%m-%d")
    night = now.hour >= 23 or now.hour < 7
    test = os.environ.get("ALERT_TEST", "").strip() == "1"
    try:
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:  # noqa: BLE001
        state = {}
    state = {k: v for k, v in state.items() if v.get("date", "") >= (now - timedelta(days=3)).strftime("%Y-%m-%d")}

    hits, status = [], []

    def check(key, t, line):
        """Meldet, wenn die Stufe heute neu oder schlimmer ist."""
        if not t:
            return
        prev = state.get(key, {})
        if prev.get("date") == today and abs(prev.get("tier", 0)) >= abs(t):
            return
        if night and abs(t) < 2:
            return
        state[key] = {"date": today, "tier": t}
        hits.append((abs(t), t < 0, line))

    # Bitcoin (rund um die Uhr)
    try:
        meta, c = quote(BTC[0], "2d", "1h")
        last = meta.get("regularMarketPrice") or c[-1]
        d24 = (last / c[-25] - 1) * 100 if len(c) > 25 else 0.0
        d1 = (last / c[-2] - 1) * 100 if len(c) > 2 else 0.0
        status.append(f"Bitcoin {de(last, 0)} $ ({pct(d24)} in 24 h)")
        t = tier(d24, BTC[2], BTC[3], BTC[4])
        check(f"BTC:{'dn' if t < 0 else 'up'}", t,
              f"{'📉' if t < 0 else '📈'} <b>Bitcoin {pct(d24)} in 24 Stunden</b> – jetzt {de(last, 0)} $")
        if d1 <= BTC_1H:
            check("BTC:1h", -1 - int((BTC_1H - d1) // 3),
                  f"⚡ <b>Bitcoin {pct(d1)} in einer Stunde</b> – jetzt {de(last, 0)} $")
    except Exception as e:  # noqa: BLE001
        print(f"  ! Bitcoin: {e}")

    if market_open(now) or test:
        for sym, name, down, up, step in INDEX_RULES:
            try:
                meta, c = quote(sym)
                last, pc = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
                if not last or not pc:
                    continue
                chg = (last / pc - 1) * 100
                status.append(f"{name} {pct(chg)}")
                t = tier(chg, down, up, step)
                check(f"{sym}:{'dn' if t < 0 else 'up'}", t,
                      f"{'📉' if t < 0 else '📈'} <b>{name} {pct(chg)}</b> heute – {de(last, 0)} Punkte")
            except Exception as e:  # noqa: BLE001
                print(f"  ! {name}: {e}")
        try:
            meta, c = quote("^VIX")
            last, pc = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
            if last and pc:
                jump = (last / pc - 1) * 100
                status.append(f"VIX {de(last, 1)} ({pct(jump)})")
                lv = sum(last >= x for x in VIX_LEVELS)
                check("VIX:lvl", -lv,
                      f"😱 <b>Angstbarometer VIX bei {de(last, 1)}</b> – Panikzone ab 30, Märkte sehr nervös")
                if jump >= VIX_JUMP:
                    check("VIX:jump", -1 - int((jump - VIX_JUMP) // 20),
                          f"😱 <b>VIX springt {pct(jump)}</b> auf {de(last, 1)} – plötzliche Angst im Markt")
        except Exception as e:  # noqa: BLE001
            print(f"  ! VIX: {e}")

        # Einzelaktien der Watchlist
        try:
            with open(WATCHLIST, encoding="utf-8") as f:
                wl = json.load(f)["tickers"]
        except Exception:  # noqa: BLE001
            wl = []
        try:
            with open(PRICES, encoding="utf-8") as f:
                pstocks = json.load(f).get("stocks", {})
        except Exception:  # noqa: BLE001
            pstocks = {}
        avgs = {tk: (p.get("vol") or {}).get("avg") for tk, p in pstocks.items()}
        try:
            with open(DISCOVER, encoding="utf-8") as f:
                disc = json.load(f).get("items", [])
        except Exception:  # noqa: BLE001
            disc = []
        for d in disc:
            avgs.setdefault(d["tk"], (d.get("vol") or {}).get("avg"))
        known = {x["tk"] for x in wl}
        moves, vols = [], []
        for item in wl + [{"tk": d["tk"], "name": d["name"], "_disc": True} for d in disc if d["tk"] not in known]:
            tk, ysym = item["tk"], item.get("yahoo", item["tk"])
            try:
                meta, c = quote(ysym)
                last, pc = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
                if not last or not pc:
                    continue
                chg = (last / pc - 1) * 100
                vt = volume_today(meta, avgs.get(tk))
                if vt and vt[2] >= VOL_MIN_DONE and vt[0] >= VOL_MIN_REAL and vt[1] >= VOL_ALERT:
                    vtier = 1 + int((vt[1] - VOL_ALERT) // 3)   # 3x, 6x, 9x ...
                    before = len(hits)
                    check(f"{tk}:vol", vtier, "")
                    if len(hits) > before:
                        hits.pop()
                        vols.append((vt[1], tk, item.get("name", tk), chg, vt[0], item.get("_disc")))
                if item.get("_disc"):
                    continue
                t = tier(chg, STOCK_DOWN, STOCK_UP, STOCK_STEP)
                before = len(hits)
                check(f"{tk}:{'dn' if t < 0 else 'up'}", t, "")
                if len(hits) > before:
                    hits.pop()
                    moves.append((chg, tk, item.get("name", tk)))
            except Exception as e:  # noqa: BLE001
                print(f"  ! {tk}: {e}")
            time.sleep(0.15)
        if moves:
            moves.sort()
            lines = [f"{'🔻' if m[0] < 0 else '🚀'} <a href=\"{PAGE}#{urllib.parse.quote(m[1])}\"><b>{esc(m[1])}</b></a> "
                     f"{esc(m[2])} {pct(m[0])}" for m in moves]
            hits.append((0.5, moves[0][0] < 0, "<b>Starke Kursbewegung in der Watchlist:</b>\n" + "\n".join(lines)))
        if vols:
            vols.sort(reverse=True)
            lines = [f"📊 <a href=\"{PAGE}#{urllib.parse.quote(v[1])}\"><b>{esc(v[1])}</b></a> {esc(v[2])}"
                     f"{' 🔎' if v[5] else ''}: hochgerechnet <b>{de(v[0], 1)}×</b> das übliche Volumen "
                     f"(bisher {de(v[4], 1)}×), Kurs {pct(v[3])}" for v in vols]
            hits.append((0.4, False, "<b>Ungewöhnlich hohes Handelsvolumen:</b>\n" + "\n".join(lines)
                         + "\n<i>Oft ein Zeichen für Nachrichten oder große Käufer/Verkäufer. 🔎 = Nasdaq-Entdecker</i>"))

    print("Stand:", " · ".join(status) or "–")
    if test and not hits:
        hits.append((0, False, "🧪 <b>Test der Eilmeldung</b> – keine Schwelle überschritten.\n" + esc(" · ".join(status))))

    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)

    if not hits:
        print("Keine neue Schwelle überschritten – keine Meldung.")
        return
    hits.sort(key=lambda h: (-h[0], not h[1]))
    head = "🚨 <b>EILMELDUNG Markt</b>" if any(h[1] for h in hits) else "⚡ <b>EILMELDUNG Markt</b>"
    if test and hits[0][0] == 0:
        head = "🧪 <b>Eilmeldung (Test)</b>"
    msg = (f"{head} · {now:%d.%m. %H:%M} Uhr\n\n" + "\n\n".join(h[2] for h in hits)
           + f"\n\n👉 <a href=\"{PAGE}\">Scanner öffnen</a>\n<i>Automatische Meldung nach festen Schwellen, keine Anlageberatung.</i>")
    print(msg)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if token and chat:
        send(token, chat, msg[:4000])
        print("Gesendet.")
    else:
        print("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID fehlen – nicht gesendet.")


if __name__ == "__main__":
    main()
