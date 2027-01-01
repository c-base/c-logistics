# c-logistics

Django-App zum Verwalten von c-base cargo crates mit NFC-Tags und gedruckten Labels.

## Konzept

- Die c-base cargo crates werden fortlaufend nummeriert; die ID ist die Nummer
  als vierstellige Hexzahl (`0001`, `0002`, … `000A` … `FFFF`).
- `0000` ist `/dev/null`, die Mülltonne. Sie wird bei der Einrichtung angelegt;
  neue Crates beginnen bei `0001`.
- NFC-Tag und QR-Code auf dem gedruckten Label zeigen beide auf dieselbe URL:
  `https://crates.c-base.org/<ID>` – die Crate-ID ist der letzte Teil der URL.
  Die frühere Form `/c/<ID>/` leitet dorthin um.
- NFC-Tags beschreiben: Manager haben auf der Seite einer Crate unter „Label &
  NFC-Tag“ den Knopf „NFC-Tag beschreiben“. Er schreibt die URL auf den Tag,
  liest sie zur Kontrolle zurück und bietet erst danach „Tag sperren
  (endgültig)“ an. Vor dem Sperren wird der Tag noch einmal gelesen: Es muss
  derselbe Tag sein und genau die URL der Crate tragen. Sperren ist nicht
  umkehrbar und nur möglich, wenn `PUBLIC_BASE_URL` gesetzt ist; die
  Rückfrage dazu kommt je Gerät nur einmal. Vom ersten Tippen auf
  „beschreiben“ bis „Fertig“ bleibt die Seite im Lesemodus: Jeder Tag, der ans
  Telefon gehalten wird, wird geprüft und gemeldet, statt dass Android seine
  Adresse öffnet und die Seite neu lädt. Das Ganze
  läuft im Browser über Web NFC und geht deshalb nur mit Chrome auf Android
  über HTTPS (auch in der installierten App); überall sonst bleibt der Knopf
  zum Kopieren der Adresse für eine NFC-App. Die Beschränkung auf Manager
  betrifft nur die Knöpfe – einen Tag mit einer anderen App zu beschreiben,
  kann die App niemandem verwehren.
- Weil die ID direkt hinter dem Hostnamen steht, gehört jeder Pfad aus höchstens
  vier Hex-Zeichen einer Crate. Neue Seiten der App dürfen deshalb nicht z. B.
  `/add`, `/feed` oder `/cafe` heißen.
- Gescannt wird mit Android-Smartphones; die URL öffnet die Crate-Seite im Browser.
- Pro Crate gibt es Inhalt (Positionen mit Menge) und einen oder mehrere
  verantwortliche Member.
- Kennt niemand die Verantwortlichen, steht dort der Platzhalter „unbecannt“.
  Er ist gewählt, solange kein Member eingetragen ist, und verschwindet von
  selbst, sobald einer eingetragen wird. „unbecannt“ ist kein echtes Konto:
  inaktiv, ohne Passwort, per Migration angelegt.
- Im Formular stehen als Haken nur „unbecannt“, man selbst und die schon
  eingetragenen Verantwortlichen. Alle anderen Member kommen über das Suchfeld
  darunter dazu (Vorschläge aus `/members/search/?q=…`, Suche in Nutzername,
  Vor- und Nachname). Ohne JavaScript gibt es das Suchfeld nicht.
- Jede Crate hat einen Haken „Needs attention“ für alles, was jemand in die
  Hand nehmen muss, z. B. wenn der Inhalt zu groß für die Kiste ist. Markierte
  Crates sind in Liste und Detailansicht gekennzeichnet; die Liste lässt sich
  auf sie einschränken. Zum Haken gehört eine Bemerkung, was genau das Problem
  ist. Sie wird gelöscht, sobald der Haken herausgenommen wird.
- Typ: Jede Crate hat einen Typ aus einer festen Auswahl, der Bezeichnung,
  Maße und Farbe der Kiste zusammenfasst, z. B. `EUROBOX 600x400x170 grau`.
  Angelegt sind die drei Euroboxen der c-base (600x400x170, 600x400x320,
  640x400x420, alle grau) und `CUSTOM` für alles, was in kein Raster passt.
  Weitere Typen (etwa Postkisten) legt ein Admin unter `/admin/` bei „Typen“
  an; ein Typ, den noch Crates verwenden, lässt sich nicht löschen.
- Inhalt umziehen: Auf der Seite einer Crate führt „Inhalt umziehen“ nach
  `/<ID>/move/`. Dort die ID der Ziel-Crate eingeben; die Seite zeigt dann
  nebeneinander, was umzieht und was aus der Ziel-Crate im Tausch zurückkommt.
  Erst der Knopf darunter zieht um. Die beiden Crates tauschen Bezeichnung,
  Beschreibung, Verantwortliche, Lagerort, Tags, „Needs attention“ samt
  Bemerkung, Inhalt und Fotos; es geht nichts verloren, und derselbe Umzug
  noch einmal macht ihn rückgängig. ID und Typ bleiben bei der jeweiligen
  Kiste. `0000` nimmt an keinem Umzug teil.
- Leeren: „Leeren“ auf der Seite einer Crate nimmt nach einer Rückfrage alle
  Positionen, Fotos und Tags heraus und setzt das Tag `status:empty` (es wird
  bei Bedarf angelegt). Bezeichnung, Beschreibung, Verantwortliche, Lagerort
  und „Needs attention“ bleiben. Der Stand davor steht im Verlauf und lässt
  sich dort wiederherstellen. `0000` lässt sich nicht leeren.
- Verlauf: Jede Änderung an einer Crate wird mit Zeitpunkt, Member und einer
  kurzen Notiz aufgezeichnet (django-reversion) – Angaben, Positionen, Fotos,
  Tags, Umzüge. Unten auf der Seite der Crate führt „Verlauf“ nach
  `/<ID>/history/`. Jeder ältere Stand lässt sich neben dem jetzigen ansehen
  und wiederherstellen. Wiederherstellen setzt nur diese eine Crate zurück und
  ist selbst ein Eintrag im Verlauf, lässt sich also ebenfalls zurücknehmen.
  Der Verlauf beginnt mit der ersten Änderung nach der Einführung; der Stand
  davor wird dabei als „Ausgangsstand“ festgehalten. Änderungen im Admin
  stehen ebenfalls im Verlauf, gelöschte Crates stellt der Admin wieder her.
- Fotodateien bleiben nach dem Löschen eines Fotos liegen, solange ein Stand im
  Verlauf sie noch zeigt. Aufräumen:
  `python manage.py deleterevisions crates --days 180` entfernt alte Stände,
  `python manage.py purge_photo_files` danach die Dateien, die niemand mehr
  zeigt (`--dry-run` listet sie nur auf; Dateien, die jünger als eine Stunde
  sind, bleiben liegen, damit ein laufender Upload nichts verliert); als Cron-Job siehe „Betrieb im
  Container“. Muss ein Foto sofort verschwinden,
  im Admin unter „Reversion“ die Stände löschen, die es enthalten, und dann
  `purge_photo_files` ausführen.
- Crates tragen Tags mit Bereich, geschrieben `bereich:wert`, z. B. `eva:40c3`
  für eine Veranstaltung oder `transport:1`, `transport:2` für die Fuhren
  dorthin. Tags sind eine feste Auswahl: Im Formular der Crate stehen die
  gewählten als Haken da, weitere kommen über ein Feld dazu, das die übrigen
  zum Anklicken aufklappt und beim Tippen eingrenzt. Pro Bereich trägt eine
  Crate höchstens ein Tag: Wer `transport:2` setzt – im Formular, in der Liste
  für mehrere Crates oder über einen Scan-Modus –, ersetzt damit `transport:1`.
  Crates, die von früher mehrere Tags eines Bereichs tragen, behalten sie, bis
  sie das nächste Mal bearbeitet werden; das Formular verlangt dann eine
  Entscheidung.
- Die Auswahl pflegen Manager unter „verwalten“ → „tags“ in der Navigation (`/tags/`):
  anlegen (auch mehrere auf einmal), umbenennen, löschen. Beim Umbenennen
  behalten die Crates das Tag, beim Löschen verlieren sie es. Im Admin geht
  dasselbe unter „Tags“.
- Die Liste filtert nach Tags: Unter der Suche lassen sich Tags auf dieselbe
  Art hinzufügen wie im Formular; jedes gewählte gilt sofort. Mehrere Tags
  schränken weiter ein (die Crate muss alle tragen). Per Adresse:
  `/?tag=eva:40c3&tag=transport:1`. Der Tag-Filter wird im Konto gemerkt:
  Wer die Liste ohne Filter öffnet, landet wieder bei den zuletzt gewählten
  Tags, auf jedem Gerät. Das Symbol neben dem Filterfeld (durchgestrichener
  Trichter) setzt ihn zurück. Suche, „nur meine“ und „needs attention“ werden
  nicht gemerkt. Die gefilterte Liste zeigt die Anzahl;
  zusammen mit „alle auswählen“ und der Druckleiste werden daraus Labels und
  Karten für genau diese Crates. Die Suche findet Tags ebenfalls.
- Mehrere Crates auf einmal taggen: in der Liste anhaken, unten in der Leiste
  das Tag wählen und „Tag setzen“ oder „Tag entfernen“ drücken.
  Alles andere an den Crates bleibt, wie es ist.
- Packliste: Über der Liste stehen die Verweise „Packliste“ und „CSV“ für alle
  Crates, auf die Suche und Filter gerade passen, über alle Seiten hinweg
  (`/packlist/?tag=eva:40c3`, mit `format=csv` als Datei). Für einzelne
  angehakte Crates gibt es beides auch in der Druckleiste. Die Packliste ist
  eine Seite zum Ausdrucken mit Kästchen zum Abhaken; die CSV-Datei ist mit
  Semikolon getrennt und öffnet sich so direkt in Excel und LibreOffice.
- Mit `format=md` (Verweis „Markdown“) kommt die Packliste als Markdown-Datei
  mit einer Checkliste zum Abhaken (`- [ ]`), etwa für Wiki, Pad oder Issue;
  die ID verweist auf die Crate.
- Lagerorte sind optional. Die Auswahl pflegen Manager unter „verwalten“ →
  „lagerorte“ in der Navigation (`/locations/`): anlegen, Name und Beschreibung ändern,
  löschen. Beim Löschen stehen die Crates dort danach ohne Lagerort da. Im
  Admin geht dasselbe unter „Lagerorte“.
- Die Crate `0000` (/dev/null) lässt sich nicht löschen – weder über die
  Oberfläche noch im Admin.

## Labels

- Das Label ist so breit wie das 62-mm-Endlosband des Brother QL-700
  (Querformat) und je nach Schrift nur gut 17–27 mm lang.
- Links steht der QR-Code mit der Crate-URL und darunter das NFC-Logo
  (Schriftzug „NFC“ in X-Scale mit drei Funkwellen, wie auf den
  c-base-Karten). Rechts daneben drei Zeilen, die jeweils die volle Breite
  füllen: klein „c-base cargo“, groß „crate“, groß die ID. Alles andere ändert
  sich zu oft; ein Label soll nie neu gedruckt werden müssen.
- Das NFC-Logo lässt sich mit `LABEL_NFC_LOGO=0` abschalten, etwa für Labels
  ohne Tag; der QR-Code wird dann größer.
- Schrift: Der Schriftzug steht in Bai Jamjuree Bold, die ID in Orbitron
  Black, weil Orbitron die Null durchstreicht und sie so nicht mit einem O
  verwechselt wird. Über `LABEL_FONT` lässt sich alles auf `orbitron`
  umstellen (Standard: `baijamjuree`); zum Vergleichen geht auch
  `?font=…` an der Label-URL. Beide Schriften liegen mit ihrer SIL Open
  Font License in `crates/fonts/`.
- Die App liefert das Label in Druckauflösung (300 dpi) als PNG unter
  `/<ID>/label.png` und als einseitiges PDF unter `/<ID>/label.pdf`. Von
  welchem Gerät gedruckt wird, ist bewusst offen.
- PDF drucken (erprobt am QL-570 mit dem freien `ptouch`-Treiber):
  `lp -d QL-570 -o PageSize=Custom.62x33mm -o nopdfAutoRotate crate-0001.pdf`
  - Die PDF-Seite ist 62 × 33 mm: das Label (26,5 mm) plus oben und unten gut
    3 mm Rand, die der Drucker nicht bedrucken kann. Die Länge in `PageSize`
    muss zur PDF-Seite passen, sonst wird das Label beschnitten.
  - Ohne `nopdfAutoRotate` und mit `PageSize=62mm` dreht CUPS die querformatige
    Seite und druckt das Label längs aufs Band, mit viel Leerraum. Dasselbe
    passiert beim Drucken aus dem Dialog von Firefox.
- Abschneiden: kein eigener Befehl nötig, das regelt der Druckertreiber. Beim
  `ptouch`-Treiber ist der Schnitt voreingestellt (`AutoCut`); im
  Brother-Treiber des QL-700 heißen die Optionen `BrCutLabel` (alle n
  Etiketten schneiden) und `BrCutAtEnd` (am Ende des Auftrags schneiden).
- Mehrere Labels auf einmal: in der Liste Crates anhaken, dann
  - **„Labels PDF“** – ein PDF mit einer Seite pro Label (`/labels/?c=…`).
    Im PDF steht kein Schneidbefehl; der Druckertreiber schneidet nach jeder
    Seite. Gedruckt wird es mit denselben `lp`-Optionen wie ein einzelnes Label.
  - **„Labels QL-700“** – eine Druckdatei in Brothers Rasterformat
    (`/labels/?c=…&format=ql`), die den Schneidbefehl nach jedem Label selbst
    enthält. Sie geht ohne Treiber roh an den Drucker:
    `lp -d Brother_QL-700 -o raw crates-0001-0003-ql700.bin` oder direkt
    `cat crates-0001-0003-ql700.bin > /dev/usb/lp0`. Nur für 62-mm- und
    29-mm-Endlosband. Dieselbe Datei für eine einzelne Crate gibt es auf
    ihrer Detailseite unter „Label als QL-Druckdatei“.
- Labels, die zu keiner Crate gehören, stehen im Menü unter „verwalten“ → „labels“
  (`/labels/extra/`), bisher „property of c-base e.V.“: drei Zeilen in der
  Schrift der Crate-Labels, auf demselben Band, bedruckt gut 32 mm lang. Die Anzahl (bis
  100) wird dort eingestellt; heraus kommt eine QL-Druckdatei mit Schnitt nach
  jedem Label (`/labels/extra/property-of-c-base.bin?count=20`), die wie oben
  roh an den Drucker geht. Dasselbe gibt es einzeilig als schmalen Streifen
  (`property-of-c-base-1-line`): abgeschnitten 10 mm hoch, davon je 3 mm
  Vorschub vor und nach dem Druck. Zwei Arten haben eine Zeile, die nicht
  feststeht: `email` trägt die Adresse des angemeldeten Mitglieds
  (`<username>@c-base.org`, die Domain aus `MEMBER_EMAIL_DOMAIN`), `custom`
  einen Text aus dem Eingabefeld (`/labels/extra/custom.bin?text=…&count=5`),
  jede Zeile des Felds eine Zeile des Labels, bis zu 8 Zeilen mit je 60
  Zeichen. Die längste Zeile füllt die Bandbreite; bedruckt wird höchstens
  25 mm hoch, mit jeder weiteren Zeile 15 mm mehr. Eine weitere Art ist ein Eintrag in
  `EXTRA_LABELS` in `crates/labels.py`; `height_mm` legt dort die Höhe des
  abgeschnittenen Labels fest, ohne die Angabe richtet sie sich nach dem Text.
- Schilder im Design des 40C3 stehen im Menü unter „verwalten“ → „cigns“
  (`/signs/`): Überschrift in Jersey 10, darunter Textzeilen, dazu das Logo des
  Congress – nach der Vorlage „Gaffer-Bar“ (A4 quer, 180 pt über 72 pt). Jede
  Zeile des Felds ist eine Zeile des Schilds; zu lange Zeilen schrumpfen, bis
  sie auf das Blatt passen. Wählbar sind Format, Farben, Logo und sein Platz,
  ein Rahmen und ein Deko-Element aus dem Styleguide. Dazu kommt auf Wunsch
  ein QR-Code mit beliebigem Inhalt (Adresse oder Text), links, rechts, über
  oder unter dem Text und in wählbarer Grösse; er ist immer dunkel auf Weiss
  mit Ruhezone, damit er auf jedem Grund lesbar bleibt
  (`/signs/qr.svg?c=…`). Gedruckt wird aus dem
  Browser („Druccen“; im Druckdialog Ränder „keine“, Skalierung 100 %), für
  den Schwarzweiss-Laser ist „Dunkel auf Weiss“ voreingestellt. Die Adresse
  der Seite beschreibt das Schild (`/signs/?h=Gaffer-Bar&t=…`) und lässt sich
  weitergeben. Logos, Schriften und Design-Elemente liegen unter
  `crates/static/crates/40c3/` (Styleguide des 40C3, CC0; Quelle und Lizenzen
  in der `README.txt` dort), die Auswahl steht in `crates/signs.py`.
- `PUBLIC_BASE_URL` (Umgebungsvariable) legt die Adresse fest, die in QR-Code
  und NFC-Tag steht. Sie muss feststehen, bevor Labels gedruckt werden.
- `LABEL_WIDTH_PX` ist die Druckbreite der Rolle in Pixeln und damit die
  Breite des Labels (62 mm = 696, 29 mm = 306); der Inhalt skaliert mit.

## Exemplare

In der Regel braucht man jedes Label und jede Karte doppelt, eins für jede
Stirnseite der Crate. Deshalb kommt alles standardmäßig zweimal heraus:

- In der Liste steht neben den Druckknöpfen das Feld „je … ×“ (1 bis 10).
- Die Knöpfe auf der Crate-Seite nehmen die Voreinstellung; in der
  Kartenansicht lässt sie sich oben umschalten.
- An jeder Druckadresse geht `?copies=N`; die Voreinstellung steht in
  `PRINT_COPIES` (Standard 2).
- Exemplare derselben Crate stehen hintereinander: zwei Label-Seiten in Folge,
  bei A5 beide Karten auf einem Blatt.

## Karte zum Ausdrucken

Neben dem kleinen Label gibt es unter `/<ID>/card/` eine Karte mit allen
Angaben für den Farblaser: QR-Code und ID (das Label, groß), Bezeichnung,
Verantwortliche, Lagerort, Typ, Beschreibung, Inhalt und die bis zu vier
neuesten Fotos.

- Format: DIN A5 quer, zwei Karten pro A4-Blatt im Hochformat, oder mit
  `?format=a6` DIN A6 quer, vier Karten pro A4-Blatt im Querformat. Gedruckt
  wird über den Druckdialog des Browsers in 100 %, danach an den
  gestrichelten Linien schneiden.
- Für 170 mm hohe Kisten gibt es `?format=a6-170`: wie A6, aber die Karten sind
  2 cm niedriger (85 statt 105 mm), damit sie auf alle Seiten passen. Sie haben
  eine zusätzliche Schnittlinie. Höhere Kisten in derselben Auswahl bekommen
  volle Karten, Typen ohne Höhenangabe gelten als niedrig.
- Mehrere Karten zusammen: in der Liste Crates anhaken und „Karten A5“ oder
  „Karten A6“ wählen (`/cards/?c=0001&c=0002&format=a6`). Die Karten füllen
  die Blätter der Reihe nach, damit kein Platz leer bleibt.
- Fotos werden nicht beschnitten; die Seite ordnet sie so an, dass sie
  möglichst groß werden.
- Passt der Text nicht auf die Karte, verkleinert die Seite die Schrift
  schrittweise.
- Anders als das Label veraltet die Karte, wenn sich der Inhalt ändert;
  deshalb steht unten das Druckdatum.

## Fotos vom Inhalt

Auf der Crate-Seite lassen sich Fotos vom Inhalt hochladen – gedacht für das
Smartphone, mit dem man ohnehin gerade den Tag gescannt hat.

- „Foto aufnehmen“ öffnet auf dem Telefon direkt die Rückkamera, „Bilder
  auswählen“ die Galerie (auch mehrere Bilder auf einmal). Hochgeladen wird,
  sobald das Bild gewählt ist.
- Der Server dreht das Bild aufrecht, verkleinert es auf höchstens 1600 px
  Kantenlänge und speichert es als JPEG, dazu eine Vorschau mit 400 px. Dabei
  fallen alle Metadaten weg, auch der Aufnahmeort; der Dateiname vom Telefon
  wird nicht übernommen.
- Die Dateien liegen unter `media/crates/<ID>/` (Ordner über
  `DJANGO_MEDIA_ROOT` einstellbar) und werden nur an angemeldete Member
  ausgeliefert – über die App, nicht direkt vom Webserver.
- Wird ein Foto oder die Crate gelöscht, verschwinden auch die Dateien.

## Anmeldung (OAuth2 / OpenID Connect)

Member melden sich über einen OIDC-Provider an (Authorization Code Flow,
Endpunkte per Discovery). Konfiguration über Umgebungsvariablen:

| Variable | Bedeutung |
| --- | --- |
| `OIDC_ISSUER_URL` | Issuer, unter dem `/.well-known/openid-configuration` liegt |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | Zugangsdaten des Clients |
| `OIDC_SCOPE` | Standard: `openid profile email` |
| `OIDC_PROVIDER_NAME` | Name im Anmeldeknopf („mit … anmelden“), Standard: `c-base-account` |

Beim Provider als Redirect-URI eintragen: `<PUBLIC_BASE_URL>/accounts/oidc/callback/`

- Beim ersten Login wird der Member automatisch angelegt und danach über das
  `sub`-Claim wiedererkannt; Name und E-Mail werden bei jedem Login aktualisiert.
- Jede Anmeldung schreibt eine Zeile ins Log (`docker compose logs app | grep
  'OIDC login'`): den Benutzernamen, den gewährten Scope, die Namen aller
  Claims und die Werte der Gruppen-Claims (`groups`, `group`, `roles`, `role`,
  `memberOf`, `entitlements`). So zeigt sich, ob der Provider Gruppen
  mitschickt. Steht dort `groups: none`, fehlt meist ein Scope – dann z. B.
  `OIDC_SCOPE=openid profile email groups` setzen – oder der Provider gibt
  die Gruppen für diesen Client nicht frei. Name und E-Mail stehen nicht im Log.
- Gibt es beim ersten Login schon ein lokales Konto mit demselben Benutzernamen
  (`preferred_username`), übernimmt der Member dieses Konto samt Rechten und
  Crates, statt ein zweites („alice-2“) zu bekommen. Das verlässt sich darauf,
  dass der Provider Benutzernamen nur an ihre Inhaber vergibt – ein lokales
  Konto `admin` gehört also demjenigen, der beim Provider `admin` heißt.
  Ausgenommen sind „unbecannt“ und Konten, die schon zu einem anderen
  OIDC-Konto gehören.
- Früher entstand in diesem Fall ein Doppelkonto. Solche alten Paare führt
  `python manage.py merge_duplicate_members` zusammen: ohne Angabe zeigt es
  sie nur an, mit `--apply` hängt es Crates, Fotos, Gruppen und die
  SSO-Verknüpfung an das lokale Konto um und löscht das Doppelkonto.
- Als Verantwortlicher wählbar ist, wer sich einmal angemeldet hat. Für alle
  anderen können Manager einen Nick vormerken: Findet das Suchfeld bei den
  Verantwortlichen niemanden, bietet es „‹nick› als Member vormerken …“ an.
  Das legt ein Konto nur mit diesem Benutzernamen an, in Auswahllisten
  gekennzeichnet als „noch nie angemeldet“. Bei ihrer ersten Anmeldung
  übernimmt die Person es samt ihren Crates (Groß- und Kleinschreibung ist
  dabei egal). Erinnerungsmails gehen bis dahin an `<nick>@c-base.org`.
- Ob es einen vorgemerkten Nick wirklich gibt, prüft die App nicht. Ein
  Tippfehler ergibt ein Konto, das niemand übernimmt; es lässt sich im Admin
  umbenennen oder löschen. Mit einem Member-Verzeichnis (LDAP o. Ä.) wäre
  `Member.reserve` in `members/models.py` die Stelle für eine echte Prüfung.
- Die Login-Seite zeigt den Knopf für den Provider und darunter das Formular
  für lokale Konten; ohne `OIDC_ISSUER_URL` nur das Formular.
- Admin-Rechte werden nicht vom Provider übernommen, sondern im Admin vergeben.

## Manager und Erinnerungsmails

- „Manager“ ist eine Rolle für alles, was nicht jeder Member tun soll. Technisch
  ist sie die Gruppe `Manager` (per Migration angelegt). Wer dazugehört, wird im
  Admin am Member unter „Gruppen“ eingetragen; Superuser sind immer Manager.
- Erstes Recht der Rolle: die Verantwortlichen aller Crates mit „Needs
  attention“ per Mail erinnern. In der Liste steht dafür der Knopf
  „Verantwortliche erinnern …“; er führt auf `/remind/` mit einer Vorschau, wer
  welche Crates gemeldet bekommt. Verschickt wird erst nach „Mails verschicken“.
- Neue Crates legen vorerst nur Manager an („neue crate“ in der Navigation,
  `/new/`); alle anderen bekommen dort 403. Bearbeiten, Inhalt und Fotos
  pflegen darf weiter jeder Member.
- Auch das Löschen einer Crate ist Managern vorbehalten („Crate löschen …“
  unter dem Bearbeiten-Formular); alle anderen sehen den Link nicht und
  bekommen unter `/<ID>/delete/` 403. Inhaltspositionen und Fotos entfernen
  darf weiter jeder Member.
- Clonen: „Clonen“ in der Detailansicht und das Kopier-Symbol rechts in der
  Liste öffnen das Formular für eine neue Crate mit den Angaben der
  vorhandenen (`/new/?from=<ID>`). Angelegt wird erst beim Speichern, mit
  eigener ID. Der Inhalt kommt mit, wenn der Haken „Inhalt mitkopieren“
  gesetzt bleibt; Fotos und „Needs attention“ bleiben beim Original. Wie das
  Anlegen ist das Clonen Managern vorbehalten.
- Vorlagen: Über dem Formular für eine neue Crate stehen die Vorlagen zur
  Auswahl (`/new/?template=<Nummer>`); eine Vorlage füllt Bezeichnung,
  Beschreibung, Typ, Verantwortliche, Lagerort und Tags vor. Mitgeliefert wird
  „leer“ mit „unbecannt“ als Verantwortlichem. Manager pflegen die Vorlagen
  unter „verwalten“ → „vorlagen“ in der Navigation (`/templates/`). Crates behalten keine
  Verbindung zu ihrer Vorlage: Wer sie ändert oder löscht, ändert keine Crate.
- Vorlagen mit Inhalt: Im Formular einer Vorlage stehen unter „Inhalt“ ihre
  Positionen (Menge, Bezeichnung, Notiz), z. B. für eine
  „Standard-Kabelkiste“. Eine Crate aus der Vorlage startet mit diesen
  Positionen, solange der Haken „Inhalt der Vorlage übernehmen“ gesetzt
  bleibt – bei „Anzahl“ jede der neuen Crates.
- Als Vorlage speichern: „Als Vorlage speichern …“ unter dem Formular
  „Bearbeiten“ einer Crate öffnet eine neue Vorlage mit deren Angaben und
  Inhalt (`/templates/new/?from=<ID>`, nur Manager). Die Crate selbst bleibt
  unverändert; Fotos und „Needs attention“ kommen nicht mit.
- Mehrere auf einmal: „Anzahl“ im Formular für eine neue Crate (1 bis 50)
  legt dieselbe Crate mehrfach an, jede mit eigener ID – mit Vorlage, als Klon
  oder ohne beides. Entweder entstehen alle oder keine. Danach zeigt die Liste
  genau die neuen Crates, schon angehakt (`/?c=0010&c=0011`), sodass sich
  ihre Labels in einem Rutsch drucken lassen.
- Jede Person bekommt eine Mail mit allen ihren betroffenen Crates: ID,
  Bezeichnung, Bemerkung zum Problem und Link. Der Text ist fest
  (`crates/reminders.py`). Antworten gehen an den Manager, der sie ausgelöst hat.
- Empfänger ist die Adresse aus dem c-base-Account (OIDC-Claim `email`). Fehlt
  sie, gilt `<Nutzername>@c-base.org` (`MEMBER_EMAIL_DOMAIN`).
- Schutz vor Doppelversand: An der Crate wird vermerkt, wann zuletzt erinnert
  wurde. Frühestens nach `REMINDER_INTERVAL_DAYS` Tagen (Standard 7) gibt es die
  nächste Mail. Wird der Haken herausgenommen, verfällt der Vermerk.
- Crates, für die nur „unbecannt“ verantwortlich ist, bekommen keine Mail; die
  Vorschau führt sie eigens auf.
- Der Versand braucht einen SMTP-Zugang: `EMAIL_HOST`, `EMAIL_PORT`,
  `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL` (siehe
  `.env.example`). Ohne `EMAIL_HOST` wird im Betrieb nichts verschickt; in der
  Entwicklung landen die Mails in der Ausgabe des Servers.

## Optik

Die Oberfläche nutzt das c-base-Theme
[c-base-bootstrap](https://github.com/c-base/c-base-bootstrap) in der
Bootstrap-5-Fassung (Bootswatch Cyborg 5.3.8 plus `bootstrap.custom.css`).

- Das Theme ist als Git-Submodul unter `static/c-base-bootstrap/`
  eingebunden: Branch
  [`bootstrap5`](https://github.com/c-base/c-base-bootstrap/tree/bootstrap5),
  festgehalten auf einem Commit (derzeit `5c17c95`). `master` bleibt die
  Bootstrap-3-Fassung, die andere c-base-Anwendungen einbinden.
- Nach dem Klonen und nach jedem `git pull`, der das Theme anhebt, braucht es
  `git submodule update --init` (oder gleich `git clone --recurse-submodules`
  bzw. einmalig `git config submodule.recurse true`). Ohne das ist der Ordner
  leer oder steht auf dem alten Stand: `runserver` warnt nur vor fehlenden
  Verzeichnissen, der Bau des Containers bricht in beiden Fällen mit einem
  Hinweis ab. Dafür vergleicht er das Theme mit dem Fingerabdruck in
  `deploy/theme.sha256` (`deploy/theme_hash.py --check`).
- Ausgeliefert werden nur `css/`, `js/`, `fonts/` und `img/` des Themes
  (`STATICFILES_DIRS` in `config/settings.py`), nicht dessen Demoseiten.
- Theme auf einen neueren Stand heben:
  `git submodule update --remote static/c-base-bootstrap`, ansehen,
  `python deploy/theme_hash.py --write` ausführen und den neuen Stand samt
  `deploy/theme.sha256` committen. Ein Test erinnert daran.
- `crates/static/crates/app.css` ergänzt nur, was c-logistics eigen ist:
  Eingabefelder im Stil von `.terminal`, das abgedunkelte Stationsbild als
  Hintergrund, die Inhaltstabelle und Anpassungen für Smartphones.
- **Farbvarianten „amber“ und „lime“:** Das Menü „theme: blau“ in der
  Navigation bietet neben dem blauen Theme zwei Varianten an: „amber“,
  Bernstein auf Schwarz in Anlehnung an das c-beam KI-Interface
  (<https://ai.cbrp3.c-base.org/>), und „lime“, das gewohnte Theme mit Grün
  statt Blau als Akzentfarbe. Die Wahl wird am
  Konto gespeichert und gilt damit in jedem Browser, in dem man angemeldet
  ist – auch wenn ein QR-Code oder NFC-Tag die Crate woanders öffnet als in
  der installierten App. Ohne Anmeldung merkt sie sich nur der Browser.
  Dasselbe gilt für die auf- und zugeklappten Abschnitte der Detailansicht:
  sie gelten für alle Crates, getrennt für Telefon und breite Bildschirme.
  Die Varianten gehören zum Theme
  (`css/c-base-amber.css`, `css/c-base-lime.css`, `js/c-base-theme.js`,
  `fonts/Orbitron.ttf`); `crates/static/crates/theme-amber.css` und
  `theme-lime.css` setzen dazu nur die Farbvariablen aus
  `app.css` neu. Die Druckansichten bleiben, wie sie sind.
- Formulare bekommen ihr Bootstrap-Markup über `BootstrapFormMixin` und das
  Template `crates/templates/forms/bootstrap.html`.
- Das Logo unter `crates/static/crates/logo.png` stammt von c-beam.

## Als App auf dem Telefon

c-logistics lässt sich als Web-App installieren (in Chrome auf Android: Menü →
„App installieren“ bzw. „Zum Startbildschirm hinzufügen“). Sie läuft dann ohne
Adressleiste, und Links auf `crates.c-base.org` – also auch gescannte QR-Codes
und NFC-Tags – öffnen sich in der App.

- In der Detailansicht blättert Wischen nach links zur nächsten und nach
  rechts zur vorherigen Crate (Reihenfolge der IDs); dieselben Verweise stehen
  über dem Titel, und an der Tastatur blättern die Pfeiltasten links/rechts.
  Die Tasten `E`, `M` und `C` öffnen dort „Bearbeiten“, „Inhalt umziehen“
  und „Clonen“, in der Liste öffnet `N` „Neue Crate“ (Hotkeys: `data-hotkey`
  am Element, siehe `crates/static/crates/hotkeys.js`).
- Das QR-Symbol rechts im Suchfeld der Liste und „scannen“ in der Navigation
  (`/scan/`) lesen
  den QR-Code eines Labels mit der Kamera und öffnen die Crate – gedacht für
  die installierte App, die keinen eigenen Scanner hat. Langes Drücken auf das
  App-Icon bietet den Scanner direkt an. Gefolgt wird nur Codes, die auf eine
  Crate unter `PUBLIC_BASE_URL` oder der gerade benutzten Adresse zeigen.
  Gelesen wird im Browser: mit dessen `BarcodeDetector` (Chrome auf Android),
  sonst mit [jsQR](https://github.com/cozmo/jsQR) (Apache 2.0, liegt unter
  `crates/static/crates/vendor/`). Die Kamera setzt HTTPS voraus; wo das
  Telefon es anbietet, gibt es einen Knopf für das Licht.
- Über der Kamera lässt sich wählen, was ein Scan tut. „Öffnen“ ist der
  Normalfall und bei jedem Aufruf voreingestellt. In einem Scan-Modus
  (`/scan/?mode=verladen`) wird eine Crate nach der anderen gescannt, und jede
  wird sofort geändert, mit Eintrag im Verlauf: „Verladen“ setzt das Tag
  `status:verladen` (wird angelegt, falls es fehlt), „Entladen“ nimmt es wieder
  weg. Gelesen wird dort außer dem QR-Code, mit Chrome auf Android nach einem
  Tipp auf „NFC-Tags mitlesen“, auch der NFC-Tag. Unter der Kamera steht, was
  seit dem Öffnen der Seite gescannt wurde; der Rahmen ist in einem Modus
  gestrichelt. Ein weiterer Modus ist ein Eintrag in `SCAN_MODES` in
  `crates/views.py` mit den Tags, die er setzt und entfernt.
- Zwei Modi haben keine festen Tags. „Tagging“ (`/scan/?mode=tagging`): Über
  der Kamera wählt man Tags aus der festen Auswahl und ob sie gesetzt oder
  entfernt werden; die Kamera startet erst, wenn ein Tag gewählt ist, und
  auch hier ersetzt ein gesetztes Tag das bisherige desselben Bereichs.
  „Auswählen“ (`/scan/?mode=auswaehlen`) ändert nichts, sondern sammelt die
  gescannten Crates; die Sammlung übersteht ein Neuladen der Seite und bleibt,
  bis „Auswahl leeren“ gedrückt oder der Tab geschlossen wird.
- In jedem Modus öffnet „In die Liste übernehmen“ die Liste mit genau den
  gescannten Crates, alle angehakt – für Labels, Karten, Packliste oder Tags
  über die Leiste dort.
- Das Manifest kommt von `/manifest.webmanifest`, die Icons liegen unter
  `crates/static/crates/icons/`.
- Die Icons zeigen vorerst das Stationslogo aus
  [c-beam-droid](https://github.com/c-base/c-beam-droid) (`ic_launcher.png`,
  WTFPL). Das gibt es dort nur in 96 px, das große Icon ist deshalb unscharf.
  Mit einer größeren Vorlage neu erzeugen:
  `.venv/bin/python manage.py make_icons pfad/zum/logo.png` – mindestens
  512 px, transparenter Hintergrund. Ohne Angabe entsteht ein Schriftzug „crate“.
- Die Installation setzt HTTPS voraus. Offline funktioniert die App nicht; sie
  braucht den Server und die Anmeldung.

## Entwicklung

```sh
git submodule update --init   # das Theme, siehe „Optik“
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # Einstellungen, siehe unten
.venv/bin/python manage.py migrate
.venv/bin/python manage.py createsuperuser
.venv/bin/python manage.py runserver
```

Tests: `.venv/bin/python manage.py test`

## Betrieb im Container

Die App läuft als ein Container (gunicorn, statische Dateien über whitenoise)
und spricht nur HTTP. HTTPS macht ein Reverse Proxy davor, der an
`127.0.0.1:27283` weiterleitet und `Host` sowie `X-Forwarded-Proto` durchreicht.
Die Befehle gelten genauso für `podman-compose`.

```sh
git submodule update --init   # das Theme, siehe „Optik“
cp .env.example .env     # anpassen: DJANGO_SECRET_KEY, PUBLIC_BASE_URL, OIDC_…
docker compose up -d --build
docker compose exec app python manage.py createsuperuser
```

- **Datenbank:** Standard ist SQLite; die Datei liegt zusammen mit den Fotos
  im Volume `data` (`/data/db.sqlite3`, `/data/media/`). Für Postgres die
  zweite Datei dazunehmen und `POSTGRES_PASSWORD` in der `.env` setzen:
  `docker compose -f compose.yaml -f compose.postgres.yaml up -d --build`
- **Start:** Der Container bringt die Datenbank bei jedem Start selbst auf
  Stand (`migrate`).
- **Update:** `git pull`, `git submodule update --init`, dann
  `docker compose up -d --build`.
- **Sicherung:** das Volume `data` sichern (bei Postgres zusätzlich `pgdata`
  bzw. ein `pg_dump`). Für eine Kopie der SQLite-Datei im laufenden Betrieb:
  `docker compose exec app python -c "import sqlite3; sqlite3.connect('/data/db.sqlite3').backup(sqlite3.connect('/data/backup.sqlite3'))"`
- **Aufräumen:** Alte Stände im Verlauf und Fotodateien, die niemand mehr
  zeigt, räumt ein Cron-Job des Hosts weg, der die Kommandos im laufenden
  Container ausführt. In die Crontab des Benutzers, der auch
  `docker compose up` ausführt (Pfad anpassen):

  ```cron
  # am 1. jedes Monats um 04:15
  15 4 1 * * cd /srv/c-logistics && docker compose exec -T app sh -c 'python manage.py deleterevisions crates --days 180 && python manage.py purge_photo_files' >> /var/log/c-logistics-cleanup.log 2>&1
  ```

  `-T`, weil Cron kein Terminal hat. Die Dateien werden nur gelöscht, wenn das
  Entfernen der alten Stände geklappt hat. Läuft der Container zu dem
  Zeitpunkt nicht, fällt der Lauf aus; der nächste räumt entsprechend mehr
  auf. Vor dem ersten Lauf ansehen, was gelöscht würde:
  `docker compose exec app python manage.py purge_photo_files --dry-run`
- **Upload-Grenze:** Der Proxy muss Uploads bis 30 MB durchlassen (nginx:
  `client_max_body_size 30m;`), sonst scheitern Handyfotos.
- **Ohne Proxy ausprobieren:** `DJANGO_SECURE_COOKIES=0` und `localhost` in
  `DJANGO_ALLOWED_HOSTS`, dann geht die Anmeldung auch über
  `http://localhost:27283`.

## Einstellungen (.env)

Alle Einstellungen kommen aus Umgebungsvariablen. Für die lokale Arbeit stehen
sie in der Datei `.env` im Projektordner; `.env.example` ist die kommentierte
Vorlage. Die `.env` wird nicht committet, weil sie Geheimnisse enthält
(`DJANGO_SECRET_KEY`, `OIDC_CLIENT_SECRET`, `EMAIL_HOST_PASSWORD`).

- Echte Umgebungsvariablen haben Vorrang vor der Datei.
- Nach Änderungen an der `.env` den Server neu starten.

## Offene Punkte

Priorisierte Checkliste samt späteren Feature-Ideen: [TODO.md](TODO.md)
