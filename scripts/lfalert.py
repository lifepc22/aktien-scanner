#!/usr/bin/env python3
"""Aktien-Scanner: Telegram-Meldung bei neuem Einstieg- oder Ausstieg-Signal der Scanner-Trendfolge.

Liest das Signal je Aktie aus data/prices.json (→ lf, berechnet in update.py nur aus abgeschlossenen
Handelstagen) und vergleicht mit dem zuletzt gemeldeten Stand in data/lf_state.json. Jede Änderung wird
genau einmal gemeldet, alle Änderungen eines Laufs in einer Nachricht.
Beim allerersten Lauf wird nur der Stand gemerkt (sonst kämen alle laufenden Signale auf einmal).

Regel (siehe update.py → trend_signal):
  Einstieg: Minervini-Trendvorlage mind. 7/8 und Schluss über dem 20-Tage-Hoch
  Ausstieg: Trendvorlage unter 5/8 oder Schluss mehr als 10 % unter dem Einstieg
Umgebungsvariablen: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (ohne: nur Stand merken und Text ausgeben)
"""
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from notify import CUR, de, esc, pct, send, tk_link  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "data", "lf_state.json")
HEAD = "🔔 <b>SCANNER-TRENDFOLGE</b> · <i>eigene Regel, kein Märkte-&amp;-Trends-Signal</i>"
FOOT = ("<i>Regel: Einstieg bei Minervini ≥ 7/8 + Schluss über 20-Tage-Hoch · Ausstieg bei Minervini &lt; 5/8 "
        "oder −10 % vom Einstieg. Getestet 2022–2026: Trefferquote 36 %, Gewinner Ø +80 %, Verlierer Ø −9 %. "
        "Keine Anlageberatung.</i>")


def dd(iso):
    if not iso:
        return "?"
    return f"{iso[8:10]}.{iso[5:7]}." + ("" if iso[:4] == str(datetime.now(timezone.utc).year) else iso[2:4])


def money(v, p):
    cur = CUR.get(p.get("currency") or "", p.get("currency") or "")
    return f"{de(v, 0 if v >= 10000 else 2)} {cur}"


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    with open(os.path.join(ROOT, "data", "prices.json"), encoding="utf-8") as f:
        P = json.load(f)["stocks"]
    names = {}
    try:
        with open(os.path.join(ROOT, "data", "watchlist.json"), encoding="utf-8") as f:
            names = {w["tk"]: w.get("name", w["tk"]) for w in json.load(f)["tickers"]}
    except Exception:  # noqa: BLE001
        pass
    cur = {tk: {"st": p["lf"]["st"], "since": p["lf"].get("since"), "exit": (p["lf"].get("exit") or {}).get("d")}
           for tk, p in P.items() if p.get("lf")}
    try:
        with open(STATE, encoding="utf-8") as f:
            old = json.load(f).get("stocks", {})
    except Exception:  # noqa: BLE001
        old = None
    ins, outs = [], []
    if old is not None:
        # Datenlücke bei Yahoo: ein Signal, das älter ist als das zuletzt gemeldete, ist keine Neuigkeit
        for tk, s in cur.items():
            o = old.get(tk) or {}
            known = (o.get("since") if o.get("st") == "long" else o.get("exit")) or ""
            now_d = (s["since"] if s["st"] == "long" else s["exit"]) or ""
            if s["st"] != o.get("st") and known and now_d < known:
                print(f"  ~ {tk}: Signal vom {now_d or '?'} ist älter als das gemeldete vom {known} – ignoriert")
                cur[tk] = o
        for tk, s in sorted(cur.items()):
            o = old.get(tk)
            if not o:
                continue
            if s["st"] == "long" and (o["st"] != "long" or o.get("since") != s["since"]):
                ins.append(tk)
            elif s["st"] == "flat" and o["st"] == "long" and s.get("exit"):
                outs.append(tk)
    lines = []
    for tk in ins:
        p, lf = P[tk], P[tk]["lf"]
        lines += [f"🟢 <b>EINSTIEG-SIGNAL</b> · {tk_link(tk)} · {esc(names.get(tk, tk))}",
                  f"      Schluss {dd(lf['since'])}: {money(lf['ep'], p)} · {esc(lf.get('why', ''))}",
                  f"      Ausstieg, wenn Minervini unter 5/8 oder Schluss unter {money(lf['stop'], p)} (−10 %)", ""]
    for tk in outs:
        p, ex = P[tk], P[tk]["lf"]["exit"]
        lines += [f"🔴 <b>AUSSTIEG-SIGNAL</b> · {tk_link(tk)} · {esc(names.get(tk, tk))}",
                  f"      Schluss {dd(ex['d'])}: {money(ex['px'], p)} · {esc(ex['why'])}",
                  f"      Ergebnis seit Einstieg am {dd(ex.get('in'))}: <b>{pct(ex['pct'])}</b>", ""]
    if lines:
        text = "\n".join([HEAD, ""] + lines + [FOOT])
        print(text)
        token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if token and chat:
            send(token, chat, text)
            print("→ an Telegram gesendet")
        else:
            print("(kein Telegram-Zugang – nur angezeigt)")
    else:
        print("Keine neuen Trendfolge-Signale." if old is not None else "Erster Lauf: Stand gemerkt, nichts gesendet.")
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "stocks": cur}, f,
                  ensure_ascii=False, indent=0)


if __name__ == "__main__":
    main()
