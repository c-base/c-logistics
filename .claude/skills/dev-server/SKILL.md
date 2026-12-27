---
name: dev-server
description: Lokalen Django-Entwicklungsserver von c-logistics prüfen, starten, neu starten und Änderungen im Browser verifizieren. Verwenden bei "läuft der Dev-Server", "starte den runserver", "restarte", "Migrations ausführen", oder wenn eine Änderung an Templates, CSS, Views oder Druckansichten sichtbar geprüft werden soll.
---

# Dev-Server c-logistics

## Läuft er?

```sh
pgrep -af 'manage.p[y] runserver'; ss -ltnp 2>/dev/null | grep ':8000'
```

Zwei `runserver`-Prozesse sind normal: der ältere ist Djangos Autoreloader, der jüngere sein Kindprozess, der den Port hält (`pgrep -P <pid>` zeigt die Beziehung). Unterschiedliche Startzeiten bedeuten nur, dass der Reloader neu geladen hat.

Es kann ein Server aus einer früheren Session oder aus dem Terminal des Nutzers laufen. Einen zweiten auf Port 8000 nicht starten; den vorhandenen verwenden oder, wenn ein Neustart verlangt ist, erst beenden.

### Port 8000 gehört einem anderen Projekt

Auf diesem Rechner läuft zeitweise das c-base member-interface (`cbmi`) in einem Container auf Port 8000. Dann findet `pgrep` zwar `runserver`-Prozesse, aber nicht die von c-logistics. Erkennbar an:

- `pgrep -af` zeigt `runserver 0.0.0.0:8000` mit `/usr/local/bin/python` oder einer `sh -c`-Schleife statt `.venv/bin/python`,
- `ss -ltnp` nennt `pasta` als Besitzer des Ports,
- `/0001` liefert eine 404-Seite mit „URLconf defined in `cbmi.urls`“, `/` zeigt „c-base member interface“.

Den fremden Server nicht beenden. Stattdessen c-logistics auf einem freien Port starten und `browser.js` mit `--base` dorthin schicken:

```sh
.venv/bin/python manage.py runserver 127.0.0.1:8001        # im Hintergrund starten
node .claude/skills/dev-server/browser.js --base http://127.0.0.1:8001 /0001 <scratchpad>/x.png
pkill -f 'manage.p[y] runserver 127.0.0.1:8001'            # nach der Prüfung wieder beenden
```

Nach dem ersten Screenshot ansehen, ob wirklich c-logistics zu sehen ist; `href` und `width` in der Ausgabe sehen auch bei der fremden 404-Seite unauffällig aus.

## Starten

```sh
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver        # im Hintergrund starten
```

- Immer `.venv/bin/python`, nie das System-Python.
- Pakete installieren: `python3 -m pip --python .venv/bin/python install -q -r requirements.txt`. Die `.venv` auf diesem Rechner ist ohne pip angelegt (`python3 -m venv --without-pip .venv`, weil `python3-venv`/ensurepip fehlt); `.venv/bin/pip` gibt es deshalb nicht.
- Fehlt `.venv`: mit `--without-pip` wie oben anlegen und die Pakete installieren. Fehlt `.env`: `cp .env.example .env` und den Nutzer auf die Einstellungen hinweisen.
- Das Theme unter `static/c-base-bootstrap/` ist ein Git-Submodul. Nach einem Pull oder Branch-Wechsel `git submodule update --init` ausführen; Seiten ohne Styling oder die Warnung `staticfiles.W004` bei `runserver` heißen: der Ordner ist leer oder steht auf dem falschen Stand.
- Nach einem Pull, Merge oder Branch-Wechsel vor dem Start erst die Pakete nachinstallieren (ein `ModuleNotFoundError` bei jedem `manage.py`-Aufruf heißt: `requirements.txt` hat sich geändert), dann `migrate` ausführen; `showmigrations | grep '\[ \]'` zeigt, ob etwas offen ist.
- Entfernt eine offene Migration Spalten oder Tabellen, vorher `db.sqlite3` kopieren (`db.sqlite3.vor-<migration>`; das Muster `db.sqlite3.vor-*` steht lokal in `.git/info/exclude`).
- Mit `run_in_background` starten und danach warten, bis `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/` eine Antwort liefert.

## Neu starten

```sh
pkill -f 'manage.p[y] runserver'
```

Die eckige Klammer ist nötig: ohne sie trifft `pkill -f` auch die eigene Shell, sobald der Befehl Teil einer längeren Zeile ist, und bricht sie ab (Exit 144). Warten, bis `pgrep` nichts mehr findet, dann wie oben starten. Der Autoreloader lädt Python-Änderungen selbst neu; ein Neustart ist nötig nach Änderungen an `.env`, an installierten Paketen oder wenn der Server hängt.

## Änderungen prüfen

- Tests: `.venv/bin/python manage.py test 2>&1 | grep -E '^(Ran|OK|FAILED|FAIL|ERROR)'`.
- Sichtprüfung ohne den Nutzer: mit `browser.js` (nächster Punkt) einen Screenshot ins Scratchpad schreiben und mit dem Read-Tool ansehen.
- Druckansichten (`/cards/?c=…&copies=…&format=a6`): mit `chromium --headless --print-to-pdf=$HOME/snap/chromium/common/x.pdf --no-pdf-header-footer` rendern (Zielpfad wegen des Snaps dort, danach löschen; die Seite braucht eine Session) und die Seitenzahl und Kartenanzahl prüfen, nicht nur den Bildschirm-Screenshot.
- Seiten hinter dem Login (also fast alle): `browser.js` neben dieser Datei. Es legt eine temporäre Session in der lokalen Datenbank an, öffnet die Seite im Headless-Chromium, schreibt einen Screenshot und löscht die Session wieder. Aus dem Projektordner aufrufen:

  ```sh
  node .claude/skills/dev-server/browser.js --width 390 --height 800 /0001 <scratchpad>/x.png
  ```

  - `--width` unter 600 emuliert ein Telefon; für die Telefonansicht 390, für die breite 1300 (Standard).
  - `--base <adresse>` nimmt einen anderen Server als `http://127.0.0.1:8000` (siehe „Port 8000 gehört einem anderen Projekt“).
  - `--user <name>` meldet einen bestimmten Member an, sonst den ersten Superuser. Für Ansichten ohne Manager-Rechte einen Member ohne die Rolle nehmen.
  - `--pdf <datei.pdf>` druckt die Seite zusätzlich als PDF, mit der Seitengrösse aus ihrem CSS und ohne die Option „Hintergrundgrafiken“ – so wie der Druckdialog sie zuerst zeigt. Für Druckansichten hinter dem Login wie `/signs/`; danach mit `pdfinfo` und `pdftoppm` Seitenzahl und Bild prüfen.
  - `--eval '<js>'` wertet vor dem Screenshot einen Ausdruck in der Seite aus und gibt ihn aus; `--wait <ms>` ist die Zeit bis dahin (Standard 2500).
  - Ausgegeben werden immer die Adresse, auf der der Browser steht, und `width: 390 of 390`. Ist die erste Zahl größer, läuft etwas seitlich über.
  - Der Screenshot zeigt nur den sichtbaren Ausschnitt; für weiter unten `--height` vergrößern.
- Scanner (`/scan/`) prüfen: Chromium bekommt mit `--video <datei.y4m>` eine Kamera, die diese Datei zeigt. Ein Label als Video:

  ```sh
  .venv/bin/python manage.py shell -c "
  from crates.labels import label_png
  open('<scratchpad>/label.png','wb').write(label_png('https://crates.c-base.org/0001','0001'))"
  ffmpeg -v error -y -loop 1 -i <scratchpad>/label.png -vf "scale=560:-1,pad=1280:720:(ow-iw)/2:(oh-ih)/2:gray" -t 1 -r 10 -pix_fmt yuv420p <scratchpad>/label.y4m
  node .claude/skills/dev-server/browser.js --width 390 --wait 6000 --video <scratchpad>/label.y4m /scan/ <scratchpad>/scan.png
  ```

  Steht `href` danach auf `/0001`, hat der Scanner den Code gelesen. Die Adresse im Label muss zu `PUBLIC_BASE_URL` aus der `.env` oder zu `127.0.0.1:8000` passen, sonst lehnt er sie ab. Desktop-Chromium hat keinen `BarcodeDetector`; geprüft wird so der jsQR-Weg, nicht der von Chrome auf Android.
- Chromium ist hier ein Snap: Es liest und schreibt nur unter `~/snap/chromium/common/`, nicht im Scratchpad unter `/tmp`. `browser.js` kopiert das Video deshalb dorthin und holt den Screenshot über das DevTools-Protokoll; `--screenshot=<scratchpad>/…` direkt an `chromium` landet nicht im Scratchpad.
- Zeigt die Seite nach einer Template-Änderung den alten Stand, läuft der Server mit `--noreload`: Dann hält Django die Templates im Cache und braucht einen Neustart. Ohne `--noreload` starten.
- Weitere Hilfsskripte gehören ins Scratchpad.
- Meldet der Nutzer nach einer CSS- oder JS-Änderung den alten Stand, zuerst Shift-Reload vorschlagen: der Browser hält statische Dateien im Cache.

## Benutzer und Daten

- Admin anlegen: `.venv/bin/python manage.py createsuperuser` ist interaktiv; in der Agent-Shell stattdessen über `manage.py shell -c` mit einem Passwort, das dem Nutzer genannt wird.
- `db.sqlite3`, `media/` und `.env` sind lokal und nicht im Repository. Nicht löschen oder zurücksetzen, ohne zu fragen.
- Die KI-Bildbeschreibung gibt es nur auf dem Branch `feature/ai_support`, nicht auf `main`. Sie ruft die interne KI auf; nicht von sich aus auslösen.

## Git

Committen und pushen nur auf Aufforderung ("commit und push"). Feature-Arbeit auf einem `feature/…`-Branch, wenn der Nutzer einen nennt.
