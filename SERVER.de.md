# Betrieb auf einem privaten Server

[English](SERVER.md) | [Einrichtung](README.de.md) | [REST und MCP](INTEGRATION.de.md)

Slice 8 ergänzt optionale Konten, private Datensätze, benannte KB-Lesefreigaben
und Offline-Backups. Docker Compose bleibt der primäre Betriebsweg. Pro Installation
läuft genau ein Backend-Worker und ein Frontend-Prozess auf lokalem Blockspeicher.
PostgreSQL, verteilte Worker und Kubernetes gehören nicht zu diesem Slice.

## Konten aktivieren und Bestandsdaten übernehmen

Bestehende `.env` und Volumes behalten. Zuerst ein Offline-Backup erstellen, dann
diese Werte aus `.env.example` ergänzen:

```dotenv
AUTH_ENABLED=true
AUTH_ADMIN_USERNAME=admin
AUTH_ADMIN_PASSWORD=<einzigartiges Passwort mit mindestens 15 Zeichen>
AUTH_COOKIE_SECURE=true
AUTH_SESSION_HOURS=12
```

Images neu bauen und starten. Beim ersten Start werden bestehende Dokumente,
Chats, KBs, Quellen, Assistenten und Vorlagen dem ersten Administrator zugeordnet.
Originaldateien und IDs bleiben erhalten. Vor dem Ergänzen der Eigentümerfelder
werden JSON-Dateien unter `documents/.migrations/ownership-<Zeitstempel>/` gesichert.
Die Migration kann nach einem Abbruch fortgesetzt werden. Anschließend
`AUTH_ADMIN_PASSWORD` aus `.env` entfernen und die Container neu erstellen, damit
es auch aus deren Umgebung verschwindet. Spätere Starts setzen bestehende
Passwörter durch diese Variable nicht zurück.

Konten, Argon2id-Passworthashes, Token-Digests und persönliche Einstellungen liegen
in `documents/accounts.sqlite3`. Fachliche Datensätze bleiben in atomar geschriebenen
JSON-Dateien. SQLite und JSON müssen zusammenbleiben. Ein unbekanntes Kontenschema
oder ein unbeabsichtigter Rückwechsel zum Betrieb ohne Login blockiert den Start.
Nur `ALLOW_LOCAL_MODE_WITH_USERS=true` umgeht diesen Schutz ausdrücklich; damit
werden sämtliche Datensätze dem lokalen Betreiber zugänglich.

Ohne `AUTH_ENABLED` bleibt der lokale Betrieb auf Loopback erhalten. Für einen
HTTP-Test ausschließlich auf Loopback zusätzlich `AUTH_COOKIE_SECURE=false` setzen.
Auf dem Server HTTPS verwenden und sichere Cookies aktiviert lassen.

## Benutzer, Freigaben und Verzeichnisse

Anmeldung unter `/login`; **Einstellungen → Account** beziehungsweise `/account`
öffnet Passwortwechsel, persönliche API-Tokens und KB-Freigaben. Administratoren
können dort Benutzer anlegen, Passwörter zurücksetzen, Rollen ändern und Konten
deaktivieren. Der letzte aktive Administrator kann weder deaktiviert noch
herabgestuft werden.

Chats, Anhänge, Assistenten, Vorlagen und Quellen sind privat. Bibliotheksdokumente
werden über ausdrücklich freigegebene KBs lesbar. Inhalt und Freigaben verwaltet
weiterhin der Eigentümer. Identische Uploads werden nur innerhalb desselben
Benutzers wiederverwendet. Nach Entzug einer Freigabe sind neue Abrufe und Suchen
gesperrt; bereits in einem Chat gespeicherte Belegauszüge bleiben Bestandteil
dieses Chats. Deaktivierte Konten behalten ihre Daten und Freigaben; eine erneute
Aktivierung kann den Zugriff wiederherstellen. Die Administratorrolle erlaubt die
Kontenverwaltung und gewährt keinen Zugriff auf fremde private Inhalte.

Administratoren weisen jedem Konto absolute **Quellverzeichnisse** zu. Neue Konten,
auch Administratoren, haben zunächst keinen Zugriff auf das Server-Dateisystem.
Genehmigte Verzeichnisse schreibgeschützt in den Backend-Container einbinden und
deren Containerpfade zuweisen, etwa `/sources/alice`. Quellen müssen darunter liegen.
Interner Anwendungsspeicher und aus dem Quellverzeichnis herausführende Datei-Symlinks
sind ausgeschlossen. Automatische Synchronisation verwendet die Rechte des
Eigentümers. Deaktivierung oder Entzug eines Quellverzeichnisses verhindert weitere
Läufe. Der optionale statische Betreiber-Token besitzt volle Wartungsrechte.

Browser-Sitzungen gelten für `AUTH_SESSION_HOURS`, persönliche Tokens für 1–90 Tage.
Tokens werden einmal angezeigt, als Digest gespeichert und einzeln widerrufen.
Passwortwechsel, Zurücksetzen, Rollenänderung und Deaktivierung widerrufen alle
Tokens des Kontos. Anmeldeversuche sind pro Benutzername und Backend-Gegenstelle
begrenzt; alle Frontend-Anmeldungen teilen sich dabei die Gegenstellen-Grenze.
Cookies sind HttpOnly und SameSite Strict; Kontoformulare prüfen CSRF und Origin.
Gradio-Zustand, Ereigniswarteschlangen und Uploads sind an Konten gebunden.
Chat-Downloads verwenden authentifizierte Routen. Private Cache-Dateien sind nicht
über Gradio abrufbar. Ungesendete Entwürfe und temporäre Uploads gehören zur Sitzung;
nach einem Frontend-Neustart die Seite neu laden und Dateien erneut anhängen.

Zur Offline-Kontowiederherstellung das Backend stoppen. Das CLI verwendet dessen
Datenvolume und liest Passwörter verdeckt, ohne sie als Argument zu übergeben:

```sh
docker compose --env-file .env -f deploy/compose.yaml stop frontend backend
docker compose --env-file .env -f deploy/compose.yaml run --rm --no-deps backend python -m rag.auth_cli reset-password admin
# Alternativ vor dem ersten Serverstart:
# ... python -m rag.auth_cli create admin --admin
```

## Persönliche REST- und MCP-Zugänge

Persönliche Tokens werden als `Authorization: Bearer <Token>` an die bestehenden
`/api/v1`-Routen gesendet und besitzen genau die Rechte ihres Kontos. Für die
Wissens-API und MCP zusätzlich `KNOWLEDGE_SERVICE_ENABLED=true` gemäß
[INTEGRATION.de.md](INTEGRATION.de.md) konfigurieren. Persönliche Tokens sehen
eigene und benannt freigegebene KBs; statische Integrationstokens behalten ihre
separate globale KB-Liste. MCP bleibt lesend. Erlaubte Hostnamen ausdrücklich
konfigurieren. Das Frontend ersetzt einen Benutzer-Token im Servermodus niemals
durch `INTERNAL_API_TOKEN`.

## Offline-Backup erstellen

Frontend und Backend stoppen, Qdrant weiterlaufen lassen. Auch andere Programme
dürfen währenddessen nicht in diese Qdrant-Collection schreiben. Backend, Konten-CLI,
Neuindexierung und Backup teilen sich eine Betriebssystem-Sperre; ein zweiter
Schreiber wird abgewiesen. Wartung mit derselben Image-/Code-Version durchführen
wie die gestoppte Installation.

Im Repository ein Hostverzeichnis für Backups anlegen, beispielsweise:

```sh
mkdir -p backups
docker compose --env-file .env -f deploy/compose.yaml stop frontend backend
docker compose --env-file .env -f deploy/compose.yaml run --rm --no-deps -v "${PWD}/backups:/backups" backend python -m rag.backup create /backups/localrag-before-update.zip
```

Das eingebundene Verzeichnis muss für Container-UID 10001 schreibbar sein. In
PowerShell statt `mkdir -p` den Befehl `New-Item -ItemType Directory -Force backups`
verwenden. Der Archivpfad muss neu sein und außerhalb des Datenverzeichnisses liegen.
Bei nativer Installation aus `backend/` mit `uv run --env-file ../.env python -m
rag.backup ...` arbeiten.

Das Archiv enthält Originale, alle JSON-Dateien des Datenvolumes, eine konsistente
SQLite-Sicherung, einen Qdrant-Snapshot sowie ein Manifest mit Dateigrößen und
SHA-256-Digests. Nicht geheime Modell-, Retrieval- und Auth-Einstellungen werden
mitgesichert. `.env`, Dienst-Zugangsdaten, Docker-Volumenamen und externe Ollama-
Modelldateien separat geschützt sichern. Fehlende oder abweichende Originaldateien
lassen die Prüfung scheitern; betroffene fehlerhafte Datensätze zuerst reparieren
oder entfernen. Der temporär erzeugte Qdrant-Snapshot wird wieder gelöscht.

Das Archiv enthält private Texte und Passworthashes und ist nicht verschlüsselt.
Geschützten Offline-/verschlüsselten Speicher verwenden. Mit `create ...
--without-index` kann ausdrücklich eine Sicherung für einen späteren Indexneuaufbau
erstellt werden. Ohne anschließendes Update die ursprüngliche Installation wieder starten.

## Wiederherstellen in neue Ziele

Ein **neues leeres Datenverzeichnis/-volume** und einen **neuen Collection-Namen**
vorbereiten. Backend-Schreiber weiterhin gestoppt lassen. Nativ aus `backend/`:

```sh
uv run --env-file ../.env python -m rag.backup restore /pfad/localrag-before-update.zip --target /pfad/restored-documents --collection localrag_restored_20261229
```

Mit Compose das neue schreibbare Ziel unter `/restore` und das Archiv unter
`/backups` einbinden, dann denselben `run --rm --no-deps backend python -m rag.backup
restore ... --target /restore --collection <neuer-name>`-Aufruf verwenden.
Archivpfade, Digests, Dokumenthashes, Metadaten und Kontenschema werden vor dem
Schreiben ins Ziel geprüft. Bestehende Datenverzeichnisse, Archive und Collections
werden nicht überschrieben. Standardlimit: 10 GiB entpackte Daten; bei Bedarf
mit `restore --max-bytes <Bytes>` ausdrücklich erhöhen. Digests erkennen Schäden;
Archive nur aus vertrauenswürdiger Quelle verwenden.

Nach Restore sind Quellen pausiert und sämtliche Browser-/API-Tokens widerrufen.
Passwörter, Eigentümer, Freigaben, Profile, Chats und Einstellungen bleiben erhalten.
`restore-info.json` prüfen, `DOCUMENT_STORAGE_PATH` beziehungsweise die Compose-
Datenvolume-Zuordnung und `QDRANT_COLLECTION` auf die neuen Ziele einstellen sowie
gesicherte Embedding-/Chunking-Werte übernehmen. Bei einer Mehrbenutzer-Datenbank
`AUTH_ENABLED` aktivieren. Vor dem Umschalten des Verkehrs Readiness, Anmeldung,
einen gespeicherten Chat und die Suche nach einem bekannten Dokument prüfen.
Quellpfade kontrollieren und nur die gewünschten Quellen wieder aktivieren.

`restore ... --rebuild` ignoriert den Snapshot und markiert alle Dokumente als
wartend. Dasselbe passiert bei einem Archiv ohne Index. Der Backend-Start baut
den Index dann aus den Originalen mit dem aufgezeichneten Embedding-Modell auf.
Alternativ steht offline `python -m rag.reindex --target-collection <weiterer-neuer-name>
--embedding-model <installiertes-modell>` bereit. Vorherige Daten und Collection
bis zur erfolgreichen Prüfung behalten. Das benötigte Ollama-Modell muss bereits
installiert sein; aus dem Archiv wird kein Modell heruntergeladen.

## Proxy, externe Dienste und Updates

Das Compose-Frontend bleibt an `127.0.0.1` gebunden. HTTPS am vorhandenen Reverse
Proxy terminieren und die Anwendung an der **Domain-Wurzel** betreiben. Host und
Origin erhalten, Streaming ohne Pufferung und ausreichend große Requests erlauben.
Ein nginx-Beispiel für einen bestehenden TLS-Virtual-Host steht in
[SERVER.md](SERVER.md#proxy-external-services-and-updates). Weitergeleitete Header
in uvicorn nur vom eigenen Proxy akzeptieren. Für REST/MCP den Loopback-Override
und eine entsprechend geschützte Proxy-Route nutzen; Bearer-Authentifizierung und
Hostnamenliste beibehalten. Qdrant und Ollama nicht direkt veröffentlichen.
Hosting unter einem URL-Unterpfad ist in diesem Slice nicht konfiguriert.

`OLLAMA_BASE_URL` und das native `QDRANT_URL` erlauben externe Dienste.
`QDRANT_SERVICE_URL` überschreibt die Compose-Adresse, ohne bestehende native
Entwicklungseinstellungen zu ändern. `QDRANT_API_KEY` authentifiziert gegenüber
einem extern gesicherten Qdrant. Für Compose-Qdrant `QDRANT_SERVICE_URL` leer lassen.
Bei externem Qdrant Frontend/Backend bauen und nur diese
mit `up -d --no-deps --wait backend frontend` starten. Das Dokumentenvolume bleibt
erforderlich. Standardgrenzen: Frontend 1 CPU / 1 GiB, Backend und Qdrant je 2 CPUs /
2 GiB; über `.env.example` anpassbar. Ollamas Speicher-/GPU-Bedarf kommt hinzu.

`/health/live` prüft den Prozess; Backend-`/health/ready` prüft zusätzlich Speicher,
Ollama, Embedding-Modell und Qdrant-Index. Die anonymen Endpunkte liefern keine
Dokumente oder Zugangsdaten. Compose prüft beim Start Liveness; Readiness vor dem
Umschalten gesondert prüfen. Ein vorübergehender Modell-/Dienstausfall soll keine
Prozess-Neustartschleife auslösen.

Updates: Schreiber stoppen, Offline-Backup erstellen, bisherigen Commit und
Konfiguration notieren, geprüfte Zielversion auschecken, neu bauen, starten und
Readiness/Dokumente/Chats prüfen. Ein einfacher Neustart baut keinen neuen Code.
Rollback nach einer Migration über das Backup in neue Ziele mit passendem älteren
Code durchführen; keine Kontendatenbank ungeprüft zurückstufen. Zum Datenerhalt
niemals `down --volumes` verwenden.
