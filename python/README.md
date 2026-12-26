# ism7mqtt (Python)

Portierung von [zivillian/ism7mqtt](https://github.com/zivillian/ism7mqtt) (Stand Commit 7991812), GPL-3.0.
XML-Definitionen und Client-Zertifikat stammen unverändert aus dem Original.

**Stand (26.12.2026):** An einem ISM7i (Software 130.1.5.2.1, `--legacy-tls`) laufen Login, Lesen
und Push-Abos mit 23 Datenpunkten (BM-2, CGB-2). Schreiben und große Parameterdateien sind an
echter Hardware noch nicht bestätigt.

**Viele Parameter:** Mit rund 115 Datenpunkten war das ISM7i nicht mehr erreichbar und musste
stromlos gemacht werden. Klein anfangen und in Gruppen erweitern.

## Installation (Python >= 3.11)

    python3 -m venv .venv
    .venv/bin/pip install .            # alte Firmware zusätzlich: '.[legacy]'

## parameter.json

`ism7config` ist **nicht** portiert: Es stützt sich auf Wolf-Bibliotheken, deren Logik nicht
als Quelltext im Repository liegt. Die Datei einmalig mit dem Original-`ism7config` erzeugen
(erneut nur nach Änderungen an der Anlage). Eine vorhandene Datei funktioniert direkt.

## Start

    .venv/bin/python -m ism7mqtt -m <mqtt-host> -i <ism7-ip> -p <passwort> -t parameter.json -d

Optionen und Umgebungsvariablen (`ISM7_*`) heißen wie im Original, Topics ebenfalls.
Neu: `--legacy-tls` / `ISM7_LEGACY_TLS=true` für SSLv3/RC4, falls der normale
TLS-1.2-Handshake fehlschlägt.

Das ISM7 erlaubt nur **eine** Verbindung: vorher das alte ism7mqtt und Smartset beenden.

## Abweichungen vom Original

- Vorzeichenbehaftete Werte werden beim Schreiben im Zweierkomplement kodiert, und es wird
  gerundet statt abgeschnitten.
- Schreiben von Typ `SSPR` multipliziert mit 255 (Original: 1/256, passt nicht zum Lesen).
- Das Passwort erscheint nicht im Debug-Log.
- Datum/Zeit immer im Format `MM/dd/yyyy HH:mm:ss` bzw. `HH:mm:ss`.
- TLS wird nicht automatisch ausgehandelt, sondern per `--legacy-tls` umgeschaltet.

## Tests

    pip install pytest && python -m pytest tests

`tests/fake_ism7.py` simuliert das ISM7 (TLS 1.2 oder SSLv3/RC4).
