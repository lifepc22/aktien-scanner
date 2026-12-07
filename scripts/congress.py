#!/usr/bin/env python3
"""Aktien-Scanner: Aktiengeschäfte von US-Abgeordneten (Repräsentantenhaus).

Offizielle, kostenlose Quelle: die Pflichtmeldungen (Periodic Transaction Reports) beim Clerk of the
House. Die Übersicht kommt als ZIP/XML, jede Meldung als PDF; wir lesen elektronisch eingereichte PDFs
aus (Ticker, Kauf/Verkauf, Datum, Betragsspanne). Handschriftlich eingescannte Meldungen bleiben außen vor.
Der Senat sperrt automatische Abrufe – daher nur das Repräsentantenhaus.

Rotierend: Übersicht höchstens alle 6 Stunden, pro Lauf höchstens CONGRESS_BATCH neue Meldungen.
Ergebnis: data/congress.json {updated, indexAt, done, trades, byTk}. CONGRESS_FORCE=1 -> größerer Schub.
"""
import io
import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "congress.json")
BASE = "https://disclosures-clerk.house.gov/public_disc/"
UA = {"User-Agent": "StockScanner/1.0 (personal research script)"}
KEEP_D = 180
TX = re.compile(r"\(([A-Z][A-Z.\-]{0,6})\)\s*(?:\[(ST|OP|EF|OT)\])?\s*(P|S \(partial\)|S|E)\s+(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+"
                r"(?:\$([\d,]+)\s*-\s*\$?([\d,]+)|Over \$([\d,]+)|\$([\d,]+))")


def fetch(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if i == 2:
                raise
            time.sleep(3 * (i + 1))


def index(years):
    rows = []
    for y in years:
        z = zipfile.ZipFile(io.BytesIO(fetch(f"{BASE}financial-pdfs/{y}FD.zip")))
        r = ET.fromstring(z.read(f"{y}FD.xml"))
        for e in r:
            if e.findtext("FilingType") != "P":
                continue
            try:
                d = datetime.strptime(e.findtext("FilingDate"), "%m/%d/%Y").date()
            except (TypeError, ValueError):
                continue
            rows.append({"id": e.findtext("DocID"), "y": y, "filed": d.isoformat(),
                         "who": f"{e.findtext('First') or ''} {e.findtext('Last') or ''}".strip(),
                         "st": e.findtext("StateDst") or ""})
    return rows


def parse(pdf):
    from pypdf import PdfReader
    text = "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages)
    text = re.sub(r"\s+", " ", text)
    out = []
    for m in TX.finditer(text):
        tk, kind, typ, d_tx = m.group(1), m.group(2), m.group(3), m.group(4)
        lo = int((m.group(6) or m.group(8) or m.group(9) or "0").replace(",", ""))
        hi = int((m.group(7) or "0").replace(",", "")) or lo
        if kind == "OP":
            continue      # Optionen auslassen, nur Aktien
        try:
            tx = datetime.strptime(d_tx, "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
        out.append({"tk": tk, "t": "P" if typ == "P" else "S" if typ.startswith("S") else "E",
                    "tx": tx, "lo": lo, "hi": hi})
    return out, len(text)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(timezone.utc)
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:  # noqa: BLE001
        old = {}
    force = os.environ.get("CONGRESS_FORCE") == "1"
    batch = int(os.environ.get("CONGRESS_BATCH", "") or (60 if force else 20))
    done = set(old.get("done", []))
    pending = old.get("pending", [])
    ia = (now - datetime.fromisoformat(old["indexAt"])).total_seconds() / 3600 if old.get("indexAt") else 99
    index_at = old.get("indexAt")
    if force or ia >= 6 or not pending and ia >= 1:
        years = [now.year] + ([now.year - 1] if now.month <= 6 else [])
        try:
            rows = index(years)
            cutoff = (now.date() - timedelta(days=KEEP_D)).isoformat()
            pending = sorted((r for r in rows if r["id"] not in done and r["filed"] >= cutoff), key=lambda r: r["filed"], reverse=True)
            index_at = now.isoformat(timespec="minutes")
            print(f"Übersicht: {len(rows)} Meldungen, {len(pending)} noch nicht gelesen")
        except Exception as e:  # noqa: BLE001
            print(f"  ! Übersicht: {e}")
    trades = old.get("trades", [])
    n_ok = n_scan = 0
    for r in pending[:batch]:
        try:
            pdf = fetch(f"{BASE}ptr-pdfs/{r['y']}/{r['id']}.pdf")
            tx, nchar = parse(pdf)
            if not tx and nchar < 400:
                n_scan += 1           # eingescannte Meldung ohne Text
            for t in tx:
                trades.append({**t, "who": r["who"], "st": r["st"], "filed": r["filed"], "doc": r["id"]})
            n_ok += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ! Meldung {r['id']}: {e}")
            continue
        done.add(r["id"])
        time.sleep(0.6)
    pending = [r for r in pending if r["id"] not in done]
    cutoff = (now.date() - timedelta(days=KEEP_D)).isoformat()
    seen, uniq = set(), []
    for t in sorted(trades, key=lambda t: (t["tx"], t["doc"]), reverse=True):
        k = (t["doc"], t["tk"], t["t"], t["tx"], t["lo"])
        if t["tx"] >= cutoff and k not in seen:
            seen.add(k)
            uniq.append(t)
    by = {}
    d90 = (now.date() - timedelta(days=90)).isoformat()
    for t in uniq:
        if t["tx"] < d90 or t["t"] not in ("P", "S"):
            continue
        b = by.setdefault(t["tk"], {"bN": 0, "sN": 0, "bLo": 0, "bHi": 0, "sLo": 0, "sHi": 0, "who": [], "last": None})
        p = "b" if t["t"] == "P" else "s"
        b[p + "N"] += 1
        b[p + "Lo"] += t["lo"]
        b[p + "Hi"] += t["hi"]
        if t["who"] not in b["who"]:
            b["who"].append(t["who"])
        b["last"] = max(b["last"] or "", t["tx"])
    out = {"updated": now.isoformat(timespec="minutes"), "indexAt": index_at, "src": "Clerk of the House (Pflichtmeldungen)",
           "done": sorted(done)[-3000:], "pending": pending[:400], "trades": uniq[:4000], "byTk": by,
           "read": {"run": n_ok, "scanned": n_scan, "left": len(pending)}}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    top = sorted(by.items(), key=lambda z: -z[1]["bN"])[:8]
    print(f"Fertig: {n_ok} Meldungen gelesen ({n_scan} eingescannt ohne Text), {len(pending)} offen, "
          f"{len(uniq)} Geschäfte (180 Tage). Meistgekauft (90 T.): {', '.join(f'{k} {v['bN']}' for k, v in top)}")


if __name__ == "__main__":
    main()
