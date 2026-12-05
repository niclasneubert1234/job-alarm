# 🔔 Job-Alarm – neue Werkstudentenstellen jeden Morgen per Mail

Ein kleines Python-Projekt, das jeden Morgen automatisch die Jobbörse der
**Bundesagentur für Arbeit** und die Job-Suchmaschine **Adzuna** nach neuen
Werkstudentenstellen im Raum Fürth / Nürnberg / Erlangen durchsucht und mir die neuen Treffer als übersichtliche
HTML-Mail schickt. Stellen bei meinen Wunschfirmen stehen dabei ganz oben.

> Entstanden als mein erstes „Vibe-Coding“-Projekt im Rahmen meines BWL-Studiums
> (Schwerpunkt Wirtschaftsinformatik).

## Das Problem

Gute Werkstudentenstellen sind oft nach wenigen Tagen weg. Jeden Tag mehrere
Suchbegriffe von Hand in Jobportale einzutippen, kostet Zeit, und man sieht
trotzdem immer wieder dieselben Anzeigen.

## Die Lösung

| Schritt | Was passiert |
|---|---|
| 1. Abfragen | Das Skript fragt für jeden Suchbegriff aus `config.json` die Jobsuche-API der Arbeitsagentur und die Adzuna-API ab (Umkreis 25 km um Fürth, Stellen der letzten 7 Tage). |
| 2. Wunschfirmen | Zusätzlich eine breite Suche nach „Werkstudent“, von der nur Stellen bei Wunschfirmen übrig bleiben, damit dort nichts durchrutscht. |
| 3. Filtern | Nur Anzeigen mit „Werkstudent“ im Titel bleiben übrig. Dieselbe Anzeige aus beiden Quellen wird über Titel + Firma erkannt und nur einmal gemeldet. |
| 4. Abgleichen | Schon gemeldete Stellen stehen in `seen.json` und werden übersprungen. |
| 5. Melden | Neue Stellen kommen als HTML-Mail per Gmail. Wunschfirmen (Siemens, Schaeffler, DATEV, KPMG, Diehl …) stehen oben. Gibt es nichts Neues, kommt keine Mail. |
| 6. Automatisieren | GitHub Actions startet das Skript täglich gegen 7 Uhr und committet die aktualisierte `seen.json` zurück ins Repo. |

```
GitHub Actions (7 Uhr) ──► job_alarm.py ──► Jobsuche-API (BA)
                                │       └──► Adzuna-API
                                │
                     seen.json ◄┤ (nur neue IDs)
                                ▼
                       HTML-Mail über Gmail SMTP
```

## Technik

- **Python 3** nur mit Standardbibliothek (`urllib`, `json`, `smtplib`, `email`), daher keine Abhängigkeiten
- **REST-APIs**: Jobsuche-Service der Bundesagentur für Arbeit (`pc/v6/jobs`), dokumentiert von [bundesAPI/jobsuche-api](https://github.com/bundesAPI/jobsuche-api), und die [Adzuna-API](https://developer.adzuna.com)
- **Robustheit**: Fällt eine Quelle aus, läuft der Alarm mit der anderen weiter
- **Zustand als Datei**: `seen.json` merkt sich gemeldete Stellen; Einträge älter als 120 Tage werden automatisch gelöscht
- **CI/CD-Scheduling**: GitHub Actions mit Cron-Zeitplan, inklusive Sommer-/Winterzeit-Logik
- **Sicherheit**: Zugangsdaten nur über Umgebungsvariablen bzw. GitHub Secrets, nie im Code

## Projektstruktur

```
job-alarm/
├── job_alarm.py                  # das Skript
├── config.json                   # Suchbegriffe, Ort, Umkreis, Wunschfirmen
├── seen.json                     # schon gemeldete Stellen (wird automatisch gepflegt)
├── .github/workflows/job-alarm.yml  # täglicher Zeitplan
└── README.md
```

## Anpassen

Alles Wichtige steht in `config.json`:

```json
{
  "ort": "Fürth",
  "umkreis_km": 25,
  "veroeffentlicht_seit_tage": 7,
  "suchbegriffe": ["Werkstudent BWL", "Werkstudent Controlling", "..."],
  "titel_muss_enthalten": ["werkstudent", "working student"],
  "wunschfirmen": ["Siemens", "Schaeffler", "DATEV", "KPMG", "Diehl", "..."]
}
```

Tipp: Die API sucht recht wörtlich, und Begriffe wie „Werkstudent Controlling“
liefern oft 0 Treffer. Wer nichts verpassen will, nimmt zusätzlich einfach
„Werkstudent“ auf: Der Titelfilter wirft Nicht-Werkstudentenjobs ohnehin raus,
die Mail wird dann aber länger, weil auch fachfremde Stellen dabei sind.

## Lokal ausführen

Voraussetzung: Python 3.9 oder neuer.

```powershell
# Testlauf: nur Ausgabe im Terminal + Mail-Vorschau in vorschau.html, keine Mail
python job_alarm.py --dry-run

# Echter Lauf mit Mail (Werte nur für dieses Terminalfenster gesetzt)
$env:GMAIL_ADDRESS = "deine.adresse@gmail.com"
$env:GMAIL_APP_PASSWORD = "abcd efgh ijkl mnop"
$env:ADZUNA_APP_ID = "..."     # optional, ohne läuft nur die Arbeitsagentur-Suche
$env:ADZUNA_APP_KEY = "..."
python job_alarm.py
```

Das App-Passwort erstellst du unter <https://myaccount.google.com/apppasswords>
(dafür muss die 2-Faktor-Anmeldung aktiv sein).

## Automatisch mit GitHub Actions

1. Repo auf GitHub anlegen und den Code pushen.
2. Unter **Settings → Secrets and variables → Actions** die Secrets
   `GMAIL_ADDRESS` und `GMAIL_APP_PASSWORD` anlegen, optional `MAIL_TO` sowie
   `ADZUNA_APP_ID` und `ADZUNA_APP_KEY` (kostenlos unter <https://developer.adzuna.com/signup>).
3. Unter **Actions → Job-Alarm → Run workflow** einmal manuell testen.

Danach läuft der Workflow jeden Morgen von selbst. Hinweis: GitHub pausiert
Zeitpläne in Repos, in denen 60 Tage lang nichts passiert. Solange neue
Stellen gefunden werden, hält der tägliche `seen.json`-Commit das Repo aktiv.

## Was ich dabei gelernt habe

- Eine (inoffiziell dokumentierte) REST-API lesen, testen und Antworten im JSON-Format auswerten
- Warum man Zustand (`seen.json`) speichert, um Duplikate zu vermeiden
- Secrets sauber vom Code trennen
- Prozesse mit GitHub Actions automatisieren, also ein kleines Stück „Business Process Automation“

## Datenquelle & Hinweis

Daten: Jobsuche-API der Bundesagentur für Arbeit (öffentlich nutzbar, aber nicht
offiziell dokumentiert, kann sich ändern) und [Jobs by Adzuna](https://www.adzuna.de)
(Nutzung für die private Jobsuche gemäß den Adzuna-Nutzungsbedingungen). Das Projekt ist privat
und nicht kommerziell; es ruft die API nur einmal täglich mit wenigen Anfragen ab.
