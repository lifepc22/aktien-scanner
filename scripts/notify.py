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
GROUPS = [("earnings", "📅 Earnings ≤ 7 Tage"), ("setup", "🚀 Setups"), ("trendbruch", "⚠️ Trendbrüche")]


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

    upd = datetime.fromisoformat(data["updated"]).astimezone(BERLIN)
    lines = [f"<b>Aktien-Scanner</b> · {now:%d.%m.%Y}", f"<i>Daten vom {upd:%d.%m. %H:%M} Uhr</i>", ""]
    for key, title in GROUPS:
        items = [s for s in sig if s["type"] == key]
        if not items:
            continue
        lines.append(f"<b>{title}</b>")
        for s in items:
            lines.append(f"• <b>{s['tk']}</b> ({s['name']}): {s['text']}")
        lines.append("")
    lines.append(f'<a href="{PAGE}">Zum Scanner</a>')
    text = "\n".join(lines)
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
