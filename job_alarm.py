"""
Job-Alarm: findet neue Werkstudentenstellen über die Jobsuche-API der
Bundesagentur für Arbeit und schickt sie per HTML-Mail (Gmail SMTP).

Aufruf:
    python job_alarm.py --dry-run     # nur Terminal-Ausgabe, keine Mail, seen.json bleibt unverändert
    python job_alarm.py               # echter Lauf: Mail senden + seen.json aktualisieren

Benötigte Umgebungsvariablen (nur für den echten Lauf):
    GMAIL_ADDRESS        deine Gmail-Adresse (Absender)
    GMAIL_APP_PASSWORD   16-stelliges App-Passwort von Google
    MAIL_TO              optional: Empfänger (Standard: GMAIL_ADDRESS)

Nur Python-Standardbibliothek, keine Installation von Paketen nötig.
"""

import argparse
import html
import json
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

API_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
API_HEADER = {"X-API-Key": "jobboerse-jobsuche"}
DETAIL_URL = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}"

SEITENGROESSE = 100   # Treffer pro API-Seite
MAX_SEITEN = 5        # Sicherheitsgrenze pro Suchbegriff
SEEN_AUFBEWAHRUNG_TAGE = 120  # alte IDs danach aus seen.json löschen, damit die Datei klein bleibt


# --- 1. Konfiguration & Zustand laden ----------------------------------------

def lade_json(pfad: Path, standard):
    if not pfad.exists():
        return standard
    with open(pfad, encoding="utf-8") as f:
        return json.load(f)


def speichere_seen(seen: dict) -> None:
    grenze = (date.today() - timedelta(days=SEEN_AUFBEWAHRUNG_TAGE)).isoformat()
    aufgeraeumt = {refnr: tag for refnr, tag in seen.items() if tag >= grenze}
    with open(SEEN_DATEI, "w", encoding="utf-8") as f:
        json.dump(aufgeraeumt, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


# --- 2. API abfragen ---------------------------------------------------------

def api_anfrage(params: dict) -> dict:
    """Eine Seite Suchergebnisse holen, mit bis zu 3 Versuchen bei Netzwerkfehlern."""
    url = API_URL + "?" + urllib.parse.urlencode(params)
    for versuch in range(1, 4):
        try:
            req = urllib.request.Request(url, headers=API_HEADER)
            with urllib.request.urlopen(req, timeout=30) as antwort:
                return json.load(antwort)
        except (urllib.error.URLError, TimeoutError) as fehler:
            if versuch == 3:
                raise
            print(f"  ! API-Fehler ({fehler}), neuer Versuch in {versuch * 5}s …")
            time.sleep(versuch * 5)
    return {}


def suche_stellen(suchbegriff: str, config: dict) -> list:
    """Alle Seiten zu einem Suchbegriff holen und die Rohdaten zurückgeben."""
    ergebnisse = []
    for seite in range(1, MAX_SEITEN + 1):
        daten = api_anfrage({
            "was": suchbegriff,
            "wo": config["ort"],
            "umkreis": config["umkreis_km"],
            "veroeffentlichtseit": config["veroeffentlicht_seit_tage"],
            "size": SEITENGROESSE,
            "page": seite,
        })
        liste = daten.get("ergebnisliste", [])
        ergebnisse.extend(liste)
        if len(ergebnisse) >= int(daten.get("maxErgebnisse", 0)) or len(liste) < SEITENGROESSE:
            break
    return ergebnisse


# --- 3. Rohdaten in ein einfaches Format bringen -----------------------------

def vereinfache(roh: dict) -> dict:
    lokationen = roh.get("stellenlokationen") or [{}]
    adresse = lokationen[0].get("adresse", {})
    ort = adresse.get("ort", "").split(",")[0]   # "Nürnberg, Mittelfranken" -> "Nürnberg"
    refnr = roh.get("referenznummer", "")
    return {
        "refnr": refnr,
        "titel": roh.get("stellenangebotsTitel") or roh.get("hauptberuf", "(ohne Titel)"),
        "firma": roh.get("firma", "(unbekannt)"),
        "ort": " ".join(x for x in [adresse.get("plz", ""), ort] if x),
        "entfernung": roh.get("entfernung"),
        "datum": roh.get("datumErsteVeroeffentlichung", ""),
        "link": roh.get("externeUrl") or DETAIL_URL.format(refnr=refnr),
    }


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


# --- 4. HTML-Mail bauen & senden ----------------------------------------------

def html_zeile(s: dict) -> str:
    e = html.escape
    datum = datetime.strptime(s["datum"], "%Y-%m-%d").strftime("%d.%m.%Y") if s["datum"] else ""
    entfernung = f" · {s['entfernung']} km" if s["entfernung"] is not None else ""
    return f"""
      <tr>
        <td style="padding:10px 8px;border-bottom:1px solid #e5e7eb;">
          <a href="{e(s['link'])}" style="color:#1d4ed8;font-weight:600;text-decoration:none;">{e(s['titel'])}</a><br>
          <span style="color:#374151;">{e(s['firma'])}</span>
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


def baue_mail_html(top: list, rest: list, config: dict) -> str:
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
    teile.append("""
    <p style="color:#9ca3af;font-size:12px;margin-top:24px;">Quelle: Jobsuche-API der Bundesagentur für Arbeit · automatisch erstellt von job_alarm.py</p>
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


# --- 5. Ablauf ----------------------------------------------------------------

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

    # Alle Suchbegriffe abfragen; dieselbe Stelle kann bei mehreren Begriffen auftauchen,
    # deshalb sammeln wir in einem dict mit der Referenznummer als Schlüssel.
    gefunden = {}
    for begriff in config["suchbegriffe"]:
        roh = suche_stellen(begriff, config)
        stellen = [vereinfache(r) for r in roh]
        passend = [s for s in stellen if s["refnr"] and passt_titel(s, config)]
        print(f"  {begriff!r}: {len(roh)} Treffer, davon {len(passend)} mit passendem Titel")
        for s in passend:
            gefunden[s["refnr"]] = s

    neu = [s for refnr, s in gefunden.items() if refnr not in seen]
    neu.sort(key=lambda s: s["datum"], reverse=True)
    top = [s for s in neu if wunschfirma(s, config)]
    rest = [s for s in neu if not wunschfirma(s, config)]

    print(f"\nInsgesamt {len(gefunden)} passende Stellen, davon {len(neu)} neu.\n")
    for s in top + rest:
        stern = "⭐ " if s in top else "   "
        print(f"{stern}{s['datum']}  {s['titel']}\n     {s['firma']} – {s['ort']}\n     {s['link']}")

    if args.dry_run:
        vorschau = BASIS_ORDNER / "vorschau.html"
        if neu:
            vorschau.write_text(baue_mail_html(top, rest, config), encoding="utf-8")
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
    sende_mail(betreff, baue_mail_html(top, rest, config))
    print(f"Mail gesendet: {betreff}")

    # Erst NACH erfolgreichem Versand als gesehen markieren –
    # schlägt die Mail fehl, kommen die Stellen beim nächsten Lauf erneut.
    heute = date.today().isoformat()
    for s in neu:
        seen[s["refnr"]] = heute
    speichere_seen(seen)


if __name__ == "__main__":
    main()
