#!/usr/bin/env python3
"""Aktien-Scanner: Handelstage je Börse (regelbasierte Feiertage, ohne Zusatzpakete).

US = NYSE/Nasdaq, DE = Xetra, UK = London. Für andere Börsen (z. B. Korea) sind keine
Feiertage hinterlegt; dort muss der Aufrufer mehr Spielraum lassen.
"""
from datetime import date, timedelta
from functools import lru_cache


def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    mo, da = divmod(h + m - 7 * n + 114, 31)
    return date(y, mo, da + 1)


def nth(y, m, wd, n):
    """n-ter Wochentag wd (0 = Mo) im Monat; n = -1 ist der letzte."""
    if n > 0:
        d = date(y, m, 1)
        return d + timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))
    d = date(y, m, 28) + timedelta(days=4)
    d -= timedelta(days=d.day)
    return d - timedelta(days=(d.weekday() - wd) % 7)


def us_observed(d):
    return d + timedelta(days={5: -1, 6: 1}.get(d.weekday(), 0))


@lru_cache(maxsize=None)
def holidays(ex, y):
    e = easter(y)
    gf, em = e - timedelta(days=2), e + timedelta(days=1)
    if ex == "US":
        ny = date(y, 1, 1)
        out = {gf, nth(y, 1, 0, 3), nth(y, 2, 0, 3), nth(y, 5, 0, -1), us_observed(date(y, 6, 19)),
               us_observed(date(y, 7, 4)), nth(y, 9, 0, 1), nth(y, 11, 3, 4), us_observed(date(y, 12, 25))}
        if ny.weekday() != 5:               # Neujahr am Samstag wird an der NYSE nicht vorgezogen
            out.add(us_observed(ny))
        return frozenset(out)
    if ex == "DE":
        return frozenset({date(y, 1, 1), gf, em, date(y, 5, 1), date(y, 12, 24), date(y, 12, 25),
                          date(y, 12, 26), date(y, 12, 31)})
    if ex == "UK":
        out = {gf, em, nth(y, 5, 0, 1), nth(y, 5, 0, -1), nth(y, 8, 0, -1)}
        for d in (date(y, 1, 1), date(y, 12, 25), date(y, 12, 26)):
            while d.weekday() >= 5 or d in out:   # Ersatz-Feiertag am nächsten freien Werktag
                d += timedelta(days=1)
            out.add(d)
        return frozenset(out)
    return frozenset()


def exchange(yahoo_symbol):
    """Börse aus dem Yahoo-Kürzel; None = keine Feiertage hinterlegt."""
    if "." not in yahoo_symbol:
        return "US"
    return {"DE": "DE", "F": "DE", "L": "UK"}.get(yahoo_symbol.rsplit(".", 1)[1])


def is_open(d, ex):
    return d.weekday() < 5 and d not in holidays(ex, d.year)


def last_open(d, ex):
    """d selbst oder der letzte Handelstag davor."""
    while not is_open(d, ex):
        d -= timedelta(days=1)
    return d


def prev_open(d, ex):
    return last_open(d - timedelta(days=1), ex)
