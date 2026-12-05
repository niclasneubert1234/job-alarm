"""
Job-Alarm: findet neue Werkstudentenstellen und schickt sie per HTML-Mail (Gmail SMTP).

Quellen:
  1. Jobsuche-API der Bundesagentur für Arbeit (immer aktiv, kein Schlüssel nötig)
  2. Adzuna-API (sammelt Anzeigen aus vielen Portalen; aktiv, sobald
     ADZUNA_APP_ID und ADZUNA_APP_KEY gesetzt sind)

Gesucht wird auf zwei Wegen:
  a) mit jedem Suchbegriff aus config.json  (z. B. "Werkstudent BWL")
  b) breit nach "Werkstudent" – davon bleiben nur Stellen bei Wunschfirmen übrig,
     damit dort nichts verloren geht, auch wenn der Titel zu keinem Suchbegriff passt.

Aufruf:
    python job_alarm.py --dry-run     # nur Terminal-Ausgabe, keine Mail, seen.json bleibt unverändert
    python job_alarm.py               # echter Lauf: Mail senden + seen.json aktualisieren

Umgebungsvariablen:
    GMAIL_ADDRESS        deine Gmail-Adresse (Absender)          – für den echten Lauf
    GMAIL_APP_PASSWORD   16-stelliges App-Passwort von Google    – für den echten Lauf
    MAIL_TO              optional: Empfänger (Standard: GMAIL_ADDRESS)
    ADZUNA_APP_ID        optional: Adzuna-Zugangsdaten
    ADZUNA_APP_KEY       optional: Adzuna-Zugangsdaten

Nur Python-Standardbibliothek, keine Installation von Paketen nötig.
"""

import argparse
import html
import json
import math
import os
import re
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

# --- Feste Einstellungen -----------------------------------------------------

BASIS_ORDNER = Path(__file__).resolve().parent
CONFIG_DATEI = BASIS_ORDNER / "config.json"
SEEN_DATEI = BASIS_ORDNER / "seen.json"

BA_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
BA_HEADER = {"X-API-Key": "jobboerse-jobsuche"}
BA_DETAIL_URL = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}"

ADZUNA_URL = "https://api.adzuna.com/v1/api/jobs/de/search/{seite}"

BREITER_BEGRIFF = "Werkstudent"   # für die Suche nach Wunschfirmen (Weg b)
MAX_SEITEN = 5                    # Sicherheitsgrenze pro Suche
SEEN_AUFBEWAHRUNG_TAGE = 120      # alte IDs danach aus seen.json löschen


# --- 1. Konfiguration & Zustand ----------------------------------------------

def lade_json(pfad: Path, standard):
    if not pfad.exists():
        return standard
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def speichere_seen(seen: dict) -> None:
    grenze = (date.today() - timedelta(days=SEEN_AUFBEWAHRUNG_TAGE)).isoformat()
    aufgeraeumt = {sid: tag for sid, tag in seen.items() if tag >= grenze}
    with open(SEEN_DATEI, "w", encoding="utf-8") as f:
        json.dump(aufgeraeumt, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


# --- 2. Hilfsfunktionen -------------------------------------------------------

def hole_json(url: str, params: dict, header: dict = None) -> dict:
    """Eine Anfrage an eine API schicken, bis zu 3 Versuche bei Netzwerkfehlern."""
    voll = url + "?" + urllib.parse.urlencode(params)
    for versuch in range(1, 4):
        try:
            req = urllib.request.Request(voll, headers=header or {})
            with urllib.request.urlopen(req, timeout=30) as antwort:
                return json.load(antwort)
        except urllib.error.HTTPError as fehler:
            # 4xx = Fehler in unserer Anfrage (z. B. falscher Schlüssel) -> kein neuer Versuch
            if fehler.code < 500 or versuch == 3:
                raise
            print(f"  ! Server-Fehler {fehler.code}, neuer Versuch in {versuch * 5}s …")
        except (urllib.error.URLError, TimeoutError) as fehler:
            if versuch == 3:
                raise
            print(f"  ! Netzwerkfehler ({fehler}), neuer Versuch in {versuch * 5}s …")
        time.sleep(versuch * 5)
    return {}


def entfernung_km(lat1, lon1, lat2, lon2):
    """Luftlinie zwischen zwei Koordinaten (Haversine-Formel)."""
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(a)))


def ohne_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


# --- 3. Quelle: Bundesagentur für Arbeit --------------------------------------

def ba_suche(begriff: str, config: dict) -> list:
    stellen = []
    for seite in range(1, MAX_SEITEN + 1):
        daten = hole_json(BA_URL, {
            "was": begriff,
            "wo": config["ort"],
            "umkreis": config["umkreis_km"],
            "veroeffentlichtseit": config["veroeffentlicht_seit_tage"],
            "size": 100,
            "page": seite,
        }, BA_HEADER)
        liste = daten.get("ergebnisliste", [])
        stellen.extend(ba_vereinfache(r) for r in liste)
        if len(stellen) >= int(daten.get("maxErgebnisse", 0)) or len(liste) < 100:
            break
    return stellen


def ba_vereinfache(roh: dict) -> dict:
    lokationen = roh.get("stellenlokationen") or [{}]
    adresse = lokationen[0].get("adresse", {})
    ort = adresse.get("ort", "").split(",")[0]   # "Nürnberg, Mittelfranken" -> "Nürnberg"
    refnr = roh.get("referenznummer", "")
    return {
        "id": refnr,   # ohne Präfix, damit die bisherigen Einträge in seen.json weiter gelten
        "quelle": "Arbeitsagentur",
        "titel": roh.get("stellenangebotsTitel") or roh.get("hauptberuf", "(ohne Titel)"),
        "firma": roh.get("firma", "(unbekannt)"),
        "ort": " ".join(x for x in [adresse.get("plz", ""), ort] if x),
        "entfernung": roh.get("entfernung"),
        "datum": roh.get("datumErsteVeroeffentlichung", ""),
        "link": roh.get("externeUrl") or BA_DETAIL_URL.format(refnr=refnr),
    }


# --- 4. Quelle: Adzuna --------------------------------------------------------

def adzuna_aktiv() -> bool:
    return bool(os.environ.get("ADZUNA_APP_ID") and os.environ.get("ADZUNA_APP_KEY"))


def adzuna_suche(begriff: str, config: dict) -> list:
    stellen = []
    for seite in range(1, MAX_SEITEN + 1):
        daten = hole_json(ADZUNA_URL.format(seite=seite), {
            "app_id": os.environ["ADZUNA_APP_ID"],
            "app_key": os.environ["ADZUNA_APP_KEY"],
            "what": begriff,
            "where": config.get("adzuna_ort", config["ort"]),
            "distance": config["umkreis_km"],
            "max_days_old": config["veroeffentlicht_seit_tage"],
            "results_per_page": 50,
            "sort_by": "date",
            "content-type": "application/json",
        })
        liste = daten.get("results", [])
        stellen.extend(adzuna_vereinfache(r, config) for r in liste)
        if len(stellen) >= int(daten.get("count", 0)) or len(liste) < 50:
            break
    return stellen


def adzuna_vereinfache(roh: dict, config: dict) -> dict:
    entfernung = None
    mitte = config.get("koordinaten")
    if mitte and roh.get("latitude") is not None and roh.get("longitude") is not None:
        entfernung = entfernung_km(mitte[0], mitte[1], roh["latitude"], roh["longitude"])
    return {
        "id": f"adzuna:{roh.get('id', '')}",
        "quelle": "Adzuna",
        "titel": ohne_html(roh.get("title")) or "(ohne Titel)",
        "firma": ohne_html((roh.get("company") or {}).get("display_name")) or "(unbekannt)",
        "ort": (roh.get("location") or {}).get("display_name", "").split(",")[0],
        "entfernung": entfernung,
        "datum": (roh.get("created") or "")[:10],
        "link": roh.get("redirect_url", ""),
    }


# --- 5. Filtern ---------------------------------------------------------------

def passt_titel(stelle: dict, config: dict) -> bool:
    woerter = [w.lower() for w in config.get("titel_muss_enthalten", [])]
    if not woerter:
        return True
    titel = stelle["titel"].lower()
    return any(w in titel for w in woerter)


def wunschfirma(stelle: dict, config: dict):
    """Gibt den Namen der Wunschfirma zurück, falls die Stelle von einer ist.

    Verglichen werden nur ganze Wörter: "EY" passt auf "EY Tax GmbH",
    aber nicht auf "Meyer GmbH"; "Siemens" passt auf "Siemens Healthineers AG".
    """
    firma = stelle["firma"].lower()
    for name in config.get("wunschfirmen", []):
        muster = r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)"
        if re.search(muster, firma):
            return name
    return None


def vergleichsschluessel(stelle: dict) -> str:
    """Erkennt dieselbe Anzeige aus zwei Quellen: Titel + Firma ohne Sonderzeichen und (m/w/d)."""
    titel = re.sub(r"\([^)]*\)", "", stelle["titel"].lower())
    firma = stelle["firma"].lower().split()[0] if stelle["firma"] else ""
    return re.sub(r"\W+", "", titel) + "|" + re.sub(r"\W+", "", firma)


# --- 6. HTML-Mail bauen & senden ----------------------------------------------

def html_zeile(s: dict) -> str:
    e = html.escape
    datum = datetime.strptime(s["datum"], "%Y-%m-%d").strftime("%d.%m.%Y") if s["datum"] else ""
    entfernung = f" · {s['entfernung']} km" if s["entfernung"] is not None else ""
    return f"""
      <tr>
        <td style="padding:10px 8px;border-bottom:1px solid #e5e7eb;">
          <a href="{e(s['link'])}" style="color:#1d4ed8;font-weight:600;text-decoration:none;">{e(s['titel'])}</a><br>
          <span style="color:#374151;">{e(s['firma'])}</span>
          <span style="color:#9ca3af;font-size:12px;"> · via {e(s['quelle'])}</span>
        </td>
        <td style="padding:10px 8px;border-bottom:1px solid #e5e7eb;color:#4b5563;white-space:nowrap;">{e(s['ort'])}{entfernung}</td>
        <td style="padding:10px 8px;border-bottom:1px solid #e5e7eb;color:#4b5563;white-space:nowrap;">{datum}</td>
      </tr>"""


def html_tabelle(stellen: list) -> str:
    zeilen = "".join(html_zeile(s) for s in stellen)
    return f"""
    <table style="width:100%;border-collapse:collapse;font-size:14px;">
      <tr style="text-align:left;color:#6b7280;font-size:12px;text-transform:uppercase;">
        <th style="padding:6px 8px;">Stelle / Firma</th><th style="padding:6px 8px;">Ort</th><th style="padding:6px 8px;">Online seit</th>
      </tr>{zeilen}
    </table>"""


def baue_mail_html(top: list, rest: list, config: dict, quellen: list) -> str:
    teile = [f"""
  <div style="font-family:Segoe UI,Arial,sans-serif;max-width:720px;margin:auto;color:#111827;">
    <h2 style="margin-bottom:4px;">Job-Alarm: {len(top) + len(rest)} neue Werkstudentenstellen</h2>
    <p style="color:#6b7280;margin-top:0;">Umkreis {config['umkreis_km']} km um {html.escape(config['ort'])} · {date.today().strftime('%d.%m.%Y')}</p>"""]
    if top:
        teile.append(f"""
    <div style="background:#fef3c7;border-left:4px solid #f59e0b;padding:8px 12px;margin:16px 0 4px;">
      <strong>⭐ Wunschfirmen ({len(top)})</strong>
    </div>{html_tabelle(top)}""")
    if rest:
        teile.append(f"""
    <h3 style="margin:24px 0 4px;">Weitere neue Stellen ({len(rest)})</h3>{html_tabelle(rest)}""")
    quellen_text = " und ".join(quellen)
    adzuna_hinweis = (' · <a href="https://www.adzuna.de" style="color:#9ca3af;">Jobs by Adzuna</a>'
                      if "Adzuna" in quellen else "")
    teile.append(f"""
    <p style="color:#9ca3af;font-size:12px;margin-top:24px;">Quellen: {quellen_text}{adzuna_hinweis} · automatisch erstellt von job_alarm.py</p>
  </div>""")
    return "".join(teile)


def sende_mail(betreff: str, html_inhalt: str) -> None:
    absender = os.environ.get("GMAIL_ADDRESS")
    passwort = os.environ.get("GMAIL_APP_PASSWORD")
    if not absender or not passwort:
        sys.exit("Fehler: GMAIL_ADDRESS und GMAIL_APP_PASSWORD müssen als Umgebungsvariablen gesetzt sein.")
    empfaenger = os.environ.get("MAIL_TO") or absender

    nachricht = MIMEMultipart("alternative")
    nachricht["Subject"] = betreff
    nachricht["From"] = absender
    nachricht["To"] = empfaenger
    nachricht.attach(MIMEText("Diese Mail ist im HTML-Format.", "plain", "utf-8"))
    nachricht.attach(MIMEText(html_inhalt, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(absender, passwort.replace(" ", ""))
        smtp.send_message(nachricht)


# --- 7. Ablauf ----------------------------------------------------------------

def sammle(quelle_name: str, suchfunktion, config: dict, gefunden: dict) -> bool:
    """Alle Suchen einer Quelle ausführen. Gibt False zurück, wenn die Quelle ganz ausfiel."""
    print(f"\n[{quelle_name}]")
    try:
        # Weg a: jeder Suchbegriff
        for begriff in config["suchbegriffe"]:
            stellen = [s for s in suchfunktion(begriff, config) if s["id"] and passt_titel(s, config)]
            print(f"  {begriff!r}: {len(stellen)} passende Stellen")
            for s in stellen:
                gefunden.setdefault(s["id"], s)
        # Weg b: breit suchen, aber nur Wunschfirmen behalten
        if config.get("wunschfirmen"):
            stellen = [s for s in suchfunktion(BREITER_BEGRIFF, config)
                       if s["id"] and passt_titel(s, config) and wunschfirma(s, config)]
            print(f"  Wunschfirmen-Suche: {len(stellen)} Stellen bei Wunschfirmen")
            for s in stellen:
                gefunden.setdefault(s["id"], s)
        return True
    except Exception as fehler:   # eine kaputte Quelle soll die andere nicht mitreißen
        print(f"  ! {quelle_name} fehlgeschlagen: {fehler}")
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Job-Alarm für Werkstudentenstellen")
    parser.add_argument("--dry-run", action="store_true",
                        help="Nur anzeigen: keine Mail, seen.json bleibt unverändert")
    args = parser.parse_args()
    # Windows-Terminals nutzen oft keine UTF-8-Ausgabe; so gibt es keinen Absturz bei Umlauten/Emoji.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    config = lade_json(CONFIG_DATEI, None)
    if config is None:
        sys.exit(f"config.json nicht gefunden: {CONFIG_DATEI}")
    seen = lade_json(SEEN_DATEI, {})

    # Arbeitsagentur zuerst: taucht dieselbe Anzeige auch bei Adzuna auf, gewinnt die BA-Version.
    gefunden = {}
    quellen = [("Arbeitsagentur", ba_suche)]
    if adzuna_aktiv():
        quellen.append(("Adzuna", adzuna_suche))
    else:
        print("Hinweis: Adzuna übersprungen (ADZUNA_APP_ID / ADZUNA_APP_KEY nicht gesetzt).")

    erfolgreich = [name for name, funktion in quellen if sammle(name, funktion, config, gefunden)]
    if not erfolgreich:
        sys.exit("Keine Quelle erreichbar – Abbruch.")

    # Doppelte Anzeigen (gleiche Stelle aus beiden Quellen) zusammenführen
    eindeutig, schluessel_gesehen = [], set()
    for s in gefunden.values():
        k = vergleichsschluessel(s)
        if k not in schluessel_gesehen:
            schluessel_gesehen.add(k)
            eindeutig.append(s)

    # Neu = weder die ID noch die Kombination Titel+Firma wurde schon gemeldet
    # (so kommt eine Stelle, die gestern über die Arbeitsagentur kam, nicht heute nochmal über Adzuna).
    neu = [s for s in eindeutig if s["id"] not in seen and vergleichsschluessel(s) not in seen]
    neu.sort(key=lambda s: s["datum"], reverse=True)
    top = [s for s in neu if wunschfirma(s, config)]
    rest = [s for s in neu if not wunschfirma(s, config)]

    print(f"\nInsgesamt {len(eindeutig)} passende Stellen, davon {len(neu)} neu.\n")
    for s in top + rest:
        stern = "⭐ " if s in top else "   "
        print(f"{stern}{s['datum']}  {s['titel']}  [{s['quelle']}]\n     {s['firma']} – {s['ort']}\n     {s['link']}")

    if args.dry_run:
        vorschau = BASIS_ORDNER / "vorschau.html"
        if neu:
            vorschau.write_text(baue_mail_html(top, rest, config, erfolgreich), encoding="utf-8")
            print(f"\n[Dry-Run] Keine Mail gesendet. Mail-Vorschau gespeichert: {vorschau}")
        else:
            print("\n[Dry-Run] Nichts Neues.")
        return

    if not neu:
        print("Nichts Neues – keine Mail.")
        return

    betreff = f"Job-Alarm: {len(neu)} neue Werkstudentenstelle{'n' if len(neu) != 1 else ''}"
    if top:
        betreff += f" (⭐ {len(top)} Wunschfirma)"
    sende_mail(betreff, baue_mail_html(top, rest, config, erfolgreich))
    print(f"Mail gesendet: {betreff}")

    # Erst NACH erfolgreichem Versand als gesehen markieren –
    # schlägt die Mail fehl, kommen die Stellen beim nächsten Lauf erneut.
    heute = date.today().isoformat()
    for s in neu:
        seen[s["id"]] = heute
        seen[vergleichsschluessel(s)] = heute
    speichere_seen(seen)


if __name__ == "__main__":
    main()
