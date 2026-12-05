#!/usr/bin/env python3
"""Aktien-Scanner: kurze Signal-Zusammenfassung per Telegram.

Liest data/signals.json und schickt eine Nachricht – aber nur, wenn es
Setups, Trendbrüche oder Earnings in <= 7 Tagen gibt.

Umgebungsvariablen: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Optional: ONLY_AT_HOUR=8  -> nur senden, wenn es in Berlin gerade 8 Uhr ist
          (der Zeitplan läuft um 6 und 7 UTC, damit Sommer- und Winterzeit passen)
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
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


def build_message(data, prices, now):
    sig = data.get("signals", [])
    earn, setup, trend = [], [], {}
    for s in sig:
        if s["type"] == "trendbruch":
            t = trend.setdefault(s["tk"], {"name": s["name"], "sma": set()})
            t["sma"].add(200 if "SMA 200" in s["text"] else 50)
        elif s["type"] == "earnings":
            earn.append(s)
        elif s["type"] == "setup":
            setup.append(s)

    as_of = max((p.get("asOf", "") for p in prices.values()), default="")
    out = [f"📊 <b>Aktien-Scanner</b> · {WD[now.weekday()]} {now:%d.%m.}"]
    if as_of:
        d = datetime.fromisoformat(as_of)
        out.append(f"<i>Schlusskurse vom {WD[d.weekday()]} {d:%d.%m.}</i>")
    counts = []
    if earn:
        counts.append(f"📅 {len(earn)} Earnings")
    if setup:
        counts.append(f"🚀 {len(setup)} Setups")
    if trend:
        counts.append(f"⚠️ {len(trend)} Trendbrüche")
    out += [" · ".join(counts), ""]

    def line(tk, name, extra):
        p = prices.get(tk)
        second = (price_txt(p) + "  ·  " if p else "") + extra
        return f"<b>{esc(tk)}</b> · {esc(name)}\n      {second}"

    if earn:
        out.append("📅 <b>EARNINGS IN ≤ 7 TAGEN</b>")
        for s in sorted(earn, key=lambda s: (prices.get(s["tk"]) or {}).get("earn") or ""):
            e = (prices.get(s["tk"]) or {}).get("earn")
            if e:
                d = datetime.fromisoformat(e)
                days = (d.date() - now.date()).days
                when = "heute" if days == 0 else "morgen" if days == 1 else f"in {days} Tagen"
                extra = f"<b>{WD[d.weekday()]} {d:%d.%m.}</b> ({when})"
            else:
                extra = esc(s["text"])
            out.append(line(s["tk"], s["name"], extra))
        out.append("")

    if setup:
        out.append("🚀 <b>SETUPS</b> <i>– Aufwärtstrend, nahe 52W-Hoch</i>")

        def dist(s):
            p = prices.get(s["tk"]) or {}
            return (p["price"] / p["hi52"] - 1) * 100 if p.get("hi52") else -99

        for s in sorted(setup, key=dist, reverse=True):
            d = dist(s)
            extra = "🏁 <b>Hoch</b>" if d > -0.05 else f"{de(abs(d), 1)} % unter Hoch"
            out.append(line(s["tk"], s["name"], extra))
        out.append("")

    if trend:
        out.append("⚠️ <b>TRENDBRÜCHE</b> <i>– Schluss unter gleitendem Schnitt</i>")
        for tk, v in sorted(trend.items(), key=lambda kv: -len(kv[1]["sma"])):
            smas = " + ".join(f"SMA {x}" for x in sorted(v["sma"]))
            mark = "‼️ " if len(v["sma"]) > 1 else ""
            out.append(line(tk, v["name"], f"{mark}unter {smas}"))
        out.append("")

    out.append(f'👉 <a href="{PAGE}">Scanner öffnen</a>')
    return "\n".join(out)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    now = datetime.now(BERLIN)
    only = os.environ.get("ONLY_AT_HOUR", "").strip()
    if only and now.hour != int(only):
        print(f"Berlin {now:%H:%M} – nicht {only} Uhr, nichts zu tun.")
        return

    with open(os.path.join(ROOT, "data", "signals.json"), encoding="utf-8") as f:
        data = json.load(f)
    sig = data.get("signals", [])
    if not sig:
        print("Keine Signale – keine Nachricht.")
        return

    prices = {}
    pp = os.path.join(ROOT, "data", "prices.json")
    if os.path.exists(pp):
        with open(pp, encoding="utf-8") as f:
            prices = json.load(f).get("stocks", {})
    text = build_message(data, prices, now)
    print(text)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("\nTELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID fehlen – nicht gesendet.")
        return

    body = urllib.parse.urlencode({"chat_id": chat, "text": text, "parse_mode": "HTML",
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        hint = ""
        if "chat not found" in detail:
            hint = ("\nTipp: TELEGRAM_CHAT_ID prüfen (nur die Zahl, bei Gruppen mit Minus) "
                    "und dem Bot vorher einmal selbst eine Nachricht schreiben.")
        sys.exit(f"Telegram-Fehler {e.code}: {detail}{hint}")
    if not res.get("ok"):
        sys.exit(f"Telegram-Fehler: {res}")
    print("\nGesendet.")


if __name__ == "__main__":
    main()
