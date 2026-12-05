# Aktien-Scanner

Persönlicher Aktien-Scanner mit Score (0–100), Fundamental-, Technik- und Risiko-Analyse und Watchlist.
Die Seite läuft über GitHub Pages; die Kurse werden werktags automatisch aktualisiert.

> Keine Anlageberatung. Alle Daten ohne Gewähr.

## Aufbau

| Datei | Zweck |
|---|---|
| `index.html` | Die Seite. Lädt beim Öffnen `data/prices.json` und überschreibt damit Kurs, Tagesänderung, Chart-Verlauf, 52-Wochen-Spanne und Earnings-Termin. Fundamentaldaten und Texte bleiben auf dem Stand der jeweiligen Analyse. |
| `data/watchlist.json` | **Die Watchlist.** Ticker hier löschen oder ergänzen. |
| `data/prices.json` | Wird vom Workflow geschrieben (Quelle: Yahoo Finance). |
| `data/signals.json` | Wird vom Workflow geschrieben: Setups, Trendbrüche, Earnings in ≤ 7 Tagen. |
| `scripts/update.py` | Holt die Daten (nur Python-Standardbibliothek). |
| `.github/workflows/update.yml` | Workflow „Kursdaten aktualisieren“: Mo–Fr 22:30 UTC und manuell. |

## Watchlist ändern

`data/watchlist.json` auf GitHub öffnen → Stift-Symbol → Einträge löschen oder hinzufügen → Commit.

```json
{ "tk": "NVDA", "name": "Nvidia" }
{ "tk": "ALV", "name": "Allianz", "yahoo": "ALV.DE" }
```

- `tk`: Kürzel wie auf der Seite.
- `yahoo` (optional): Yahoo-Symbol, falls abweichend (z. B. `.DE` Xetra, `.L` London, `.KS` Korea).
- `finnhub` (optional): Finnhub-Symbol für Earnings, falls abweichend.

Ein gelöschter Ticker verschwindet nach dem nächsten Laden auch von der Seite.
Die aktuelle Liste ist eine **Demo-Watchlist** aus der ursprünglichen Analyse. Zum Leeren einfach `"tickers": []` eintragen
(dann zeigt die Seite wieder alle eingebauten Werte mit Recherche-Stand).
Neue Ticker bekommen Kurse und Signale; eine Tiefenanalyse auf der Seite gibt es dafür erst nach einer Analyse im Chat.

## Signale (`data/signals.json`)

- **setup**: Kurs > SMA 50 > SMA 200 und höchstens 5 % unter dem 52-Wochen-Hoch.
- **trendbruch**: Schlusskurs fällt heute unter SMA 50 oder SMA 200 (gestern noch darüber).
- **earnings**: Quartalszahlen in 0–7 Tagen (Finnhub, benötigt Secret `FINNHUB_KEY`).

## Einrichtung

1. Settings → Actions → General → Workflow permissions: **Read and write**.
2. Settings → Secrets and variables → Actions → Secret `FINNHUB_KEY` (kostenloser Key von finnhub.io). Ohne Key fehlen nur die Earnings.
3. Actions → „Kursdaten aktualisieren“ → **Run workflow**.
4. Settings → Pages → Branch `main`, Ordner `/ (root)`.

Lokal testen: `python scripts/update.py` (danach die Seite über einen kleinen Webserver öffnen, z. B. `python -m http.server`).

## Chart, Bewertung, KI-Texte, Eilmeldungen

- **Chart:** `data/charts/<TICKER>.json` (2 Jahre Tageskurse, 5 Jahre Wochenkurse, Volumen), Nasdaq-Vergleich aus `INDEX_NDX.json`. Zeitraum, Tag/Woche, SMA, Markierungen, Stop-Linie und Volumen sind auf der Seite umschaltbar.
- **Bewertung:** `update.py` holt KGV, KUV, Wachstum und die letzten Quartalszahlen von Finnhub und stuft regelbasiert ein (günstig / fair / ambitioniert / teuer). Keine Anlageberatung.
- **KI-Einordnung (optional):** `scripts/texts.py` schreibt nach neuen Quartalszahlen 2–3 Sätze mit Claude Haiku (`data/texts.json`). Braucht das Secret `ANTHROPIC_API_KEY`; ohne Key wird der Schritt übersprungen.
- **Eilmeldung:** Workflow „Eilmeldung Markt“ (`scripts/alert.py`) prüft stündlich Bitcoin (24/7), Nasdaq 100, S&P 500, DAX, VIX und die Watchlist. Schwellen stehen oben im Skript. Jede Schwelle wird pro Tag einmal gemeldet, bei Verschärfung erneut; nachts nur große Ausschläge.
