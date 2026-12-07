#!/usr/bin/env python3
"""Aktien-Scanner: offizielle Quartalszahlen der US-Börsenaufsicht SEC (EDGAR, XBRL "companyfacts").

Kostenlos und ohne Schlüssel. Holt pro Lauf nur SEC_BATCH US-Werte (älteste zuerst) und jede Aktie
höchstens einmal in SEC_EVERY_H Stunden – die Zahlen ändern sich nur mit neuen Quartalsberichten.
Berechnet: Umsatz-/Gewinnwachstum zum Vorjahresquartal, Bruttomarge, Free Cashflow, Netto-Cash,
Verschuldung, Verwässerung bzw. Aktienrückkauf. Ergebnis: data/sec.json {updated, cik, stocks}.
Umgebung: SEC_FORCE=1 holt alle.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "sec.json")
UA = {"User-Agent": "StockScanner/1.0 (personal research script)", "Accept": "application/json"}

FLOW = {
    "rev": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"],
    "gp": ["GrossProfit"],
    "op": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "ni": ["NetIncomeLoss", "ProfitLoss", "ProfitLossAttributableToOwnersOfParent"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
}
INSTANT = {
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "CashAndCashEquivalents"],
    "sti": ["ShortTermInvestments", "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "debt": ["LongTermDebt", "LongTermDebtNoncurrent", "LongTermBorrowings"],
    "debtc": ["LongTermDebtCurrent", "DebtCurrent", "ShortTermBorrowings"],
    "eq": ["StockholdersEquity", "Equity", "EquityAttributableToOwnersOfParent"],
}


def get(url):
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


def cik_for(tk):
    d = get("https://efts.sec.gov/LATEST/search-index?" + urllib.parse.urlencode({"keysTyped": tk}))
    for h in d.get("hits", {}).get("hits", []):
        tks = [t.strip().upper() for t in str(h["_source"].get("tickers", "")).split(",")]
        if tk.upper() in tks:
            return int(h["_id"])
    return None


def dd(s):
    return date.fromisoformat(s)


def units(facts, names):
    """Alle Einträge der genannten Kennzahlen (Firmen wechseln die Bezeichnung, z. B. 2018 bei Umsatz)."""
    out, cur = [], None
    for ns in ("us-gaap", "ifrs-full"):
        g = facts.get(ns, {})
        for n in names:
            u = (g.get(n) or {}).get("units", {})
            if not u:
                continue
            k = "USD" if "USD" in u else "USD/shares" if "USD/shares" in u else next(iter(u))
            if cur is None:
                cur = k
            if k == cur:
                out += [dict(e, _n=n) for e in u[k]]
        if out:
            break
    return out, cur


def annual(entries):
    by = {}
    for e in entries:
        if "start" in e and 350 <= (dd(e["end"]) - dd(e["start"])).days <= 380:
            if e["end"] not in by or e["filed"] > by[e["end"]]["filed"]:
                by[e["end"]] = e
    return sorted((k, v["val"]) for k, v in by.items())


def quarters(entries):
    """Quartalswerte aus 3-Monats-Angaben und aus Jahres-/Halbjahressummen (z. B. Q4 = Jahr − 9 Monate)."""
    by = {}
    for e in entries:
        if "start" not in e or e.get("form") not in ("10-Q", "10-K", "20-F", "40-F", "10-K/A", "10-Q/A", "6-K"):
            continue
        k = (e["start"], e["end"])
        if k not in by or e["filed"] > by[k]["filed"]:
            by[k] = e
    q = {}
    for (s, e), x in by.items():
        n = (dd(e) - dd(s)).days
        if 80 <= n <= 100:
            q[e] = x["val"]
    for (s, e), x in by.items():
        n = (dd(e) - dd(s)).days
        if n > 100 and e not in q:
            prev = [(e2, y) for (s2, e2), y in by.items() if s2 == s and 80 <= (dd(e) - dd(e2)).days <= 100]
            if prev:
                q[e] = x["val"] - max(prev)[1]["val"]
    return sorted(q.items())


def latest_instant(entries):
    xs = [e for e in entries if "start" not in e]
    if not xs:
        return None, None
    x = max(xs, key=lambda e: (e["end"], e["filed"]))
    return x["val"], x["end"]


def yoy(series, end):
    """Wert des Quartals, das etwa ein Jahr vor `end` endete."""
    for e, v in series:
        if 350 <= (dd(end) - dd(e)).days <= 380:
            return v
    return None


def analyse(facts):
    out = {"q": [], "per": "Q"}
    ser, raw = {}, {}
    for k, names in FLOW.items():
        raw[k], c = units(facts, names)
        ser[k] = quarters(raw[k])
        if k == "rev":
            out["cur"] = c
    if not ser["rev"] or (dd(datetime.now(timezone.utc).date().isoformat()) - dd(ser["rev"][-1][0])).days > 200:
        # Auslandsfirmen (20-F) melden nur Jahreszahlen
        ser = {k: annual(raw[k]) for k in FLOW}
        out["per"] = "FY"
    rev = ser["rev"]
    if not rev:
        return None
    last_end = rev[-1][0]
    ends = [e for e, _ in rev][-8:]
    look = {k: dict(v) for k, v in ser.items()}
    for e in ends:
        out["q"].append({"end": e, **{k: look[k].get(e) for k in FLOW}})
    L = out["q"][-1]
    pct = lambda a, b: round((a / abs(b) - 1) * 100, 1) if a is not None and b not in (None, 0) else None  # noqa: E731
    out["end"] = last_end
    out["revYoY"] = pct(L["rev"], yoy(rev, last_end))
    out["niYoY"] = pct(L["ni"], yoy(ser["ni"], last_end)) if L["ni"] is not None and (yoy(ser["ni"], last_end) or 0) > 0 else None
    out["gm"] = round(L["gp"] / L["rev"] * 100, 1) if L["gp"] and L["rev"] else None
    out["om"] = round(L["op"] / L["rev"] * 100, 1) if L["op"] is not None and L["rev"] else None
    last4 = out["q"][-4:] if out["per"] == "Q" else out["q"][-1:]
    if len(last4) == (4 if out["per"] == "Q" else 1) and all(x["rev"] for x in last4):
        out["revTTM"] = sum(x["rev"] for x in last4)
        if all(x["ni"] is not None for x in last4):
            out["niTTM"] = sum(x["ni"] for x in last4)
        if all(x["ocf"] is not None for x in last4):
            cap = sum(abs(x["capex"] or 0) for x in last4)
            out["fcfTTM"] = sum(x["ocf"] for x in last4) - cap
            out["fcfM"] = round(out["fcfTTM"] / out["revTTM"] * 100, 1)
    # Wachstum beschleunigt sich? (letztes Quartal vs. Quartal davor, jeweils zum Vorjahr)
    if len(rev) >= 6 and out["per"] == "Q":
        prev_end = rev[-2][0]
        out["revYoYPrev"] = pct(rev[-2][1], yoy(rev, prev_end))
    inst = {}
    for k, names in INSTANT.items():
        ent, _ = units(facts, names)
        inst[k], inst[k + "_end"] = latest_instant(ent)
    cash = (inst["cash"] or 0) + (inst["sti"] or 0)
    debt = (inst["debt"] or 0) + (inst["debtc"] or 0)
    out["cash"], out["debt"], out["eq"] = cash or None, debt, inst["eq"]
    out["netCash"] = cash - debt if (inst["cash"] is not None) else None
    out["de"] = round(debt / inst["eq"], 2) if inst["eq"] and inst["eq"] > 0 else None
    sh = facts.get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    sh = sorted({e["end"]: e["val"] for e in sh}.items())
    if len(sh) >= 2:
        now_e, now_v = sh[-1]
        old = [v for e, v in sh if 330 <= (dd(now_e) - dd(e)).days <= 400]
        if old:
            out["shYoY"] = round((now_v / old[-1] - 1) * 100, 2)
    return out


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
    with open(os.path.join(DATA, "watchlist.json"), encoding="utf-8") as f:
        wl = [x for x in json.load(f)["tickers"] if not x.get("yahoo")]
    force = os.environ.get("SEC_FORCE") == "1"
    batch = int(os.environ.get("SEC_BATCH", "") or 8)
    every = float(os.environ.get("SEC_EVERY_H", "") or 20)
    cik, stocks = old.get("cik", {}), old.get("stocks", {})
    age = lambda tk: (now - datetime.fromisoformat(stocks[tk]["at"])).total_seconds() / 3600 if stocks.get(tk, {}).get("at") else 1e9  # noqa: E731
    todo = sorted((x for x in wl if force or age(x["tk"]) >= every), key=lambda x: -age(x["tk"]))
    todo = todo if force else todo[:batch]
    if not todo:
        print("SEC-Zahlen sind aktuell – nichts zu tun.")
        return
    done = 0
    for x in todo:
        tk = x["tk"]
        sym = x.get("finnhub", tk).replace(".", "-")
        try:
            if tk not in cik:
                cik[tk] = cik_for(sym) or cik_for(sym.replace("-", ""))
                time.sleep(0.3)
            if not cik[tk]:
                stocks[tk] = {"at": now.isoformat(timespec="minutes"), "err": "keine SEC-Nummer (ausländischer Emittent?)"}
                continue
            d = get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik[tk]:010d}.json")
            a = analyse(d.get("facts", {}))
            subs = get(f"https://data.sec.gov/submissions/CIK{cik[tk]:010d}.json").get("filings", {}).get("recent", {})
            last = next(((f, dte) for f, dte in zip(subs.get("form", []), subs.get("filingDate", []))
                         if f in ("10-Q", "10-K", "20-F", "40-F", "6-K")), (None, None))
            stocks[tk] = {**(a or {"err": "keine Quartalszahlen im XBRL"}), "form": last[0], "filed": last[1],
                          "at": now.isoformat(timespec="minutes"), "asOf": now.date().isoformat()}
            done += 1
            a = a or {}
            print(f"  ✓ {tk}: Quartal bis {a.get('end')}, Umsatz {a.get('revYoY')} % zum Vorjahr, "
                  f"FCF-Marge {a.get('fcfM')} %, Netto-Cash {round((a.get('netCash') or 0) / 1e9, 1)} Mrd., Aktien {a.get('shYoY')} %")
        except Exception as e:  # noqa: BLE001
            print(f"  ! {tk}: {e}")
        time.sleep(0.4)     # SEC erlaubt 10 Abfragen/Sekunde – wir bleiben weit darunter
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"updated": now.isoformat(timespec="minutes"), "src": "SEC EDGAR (XBRL)", "cik": cik, "stocks": stocks},
                  f, ensure_ascii=False, indent=0)
    print(f"Fertig: {done} von {len(todo)} Werten geholt, {sum(1 for s in stocks.values() if s.get('rev') or s.get('q'))} mit Zahlen.")


if __name__ == "__main__":
    main()
