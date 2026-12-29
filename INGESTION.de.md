# Dokumentenorganisation, Texterkennung und Quellen

[English](INGESTION.md) | [Einrichtung](README.de.md) | [Serverzugriff](SERVER.de.md)

## Metadaten und Originale

Eine Bibliothekszeile auswählen und **Dokumentenmetadaten** öffnen: Dateityp,
Größe, vorhandene Erstellungs-/Änderungsdaten, Import/Indexdatum, Inhaltshash,
Embedding-Modell, Parser, Fortschritt und Inhaltsversion werden angezeigt.
Unbekannte Altbestandsdaten bleiben leer; Quellenimporte ergänzen verfügbare
Dateisystem-Zeitstempel. Tags zeilenweise eingeben und manuelle KB-Zuordnungen
speichern. Benannte Leser freigegebener KBs können Metadaten und Originale lesen,
aber nicht ändern. Private KB-Zuordnungen bleiben verborgen. Im KB-Bereich lassen
sich Name und Beschreibung einer Wissensdatenbank bearbeiten.

**Metadatenfilter** kombiniert Dateinamensuche/KB-Auswahl mit Dateityp, Status,
Tag, Quelle, UTC-Importdatum und Größenbereich. Die Übersicht zeigt gefilterte/
gesamte Dokumentanzahl, Datenmenge und Abschnitte. REST: `GET /api/v1/documents`
mit Filterparametern, `GET /api/v1/documents/stats`, `PATCH /api/v1/documents/{id}`
mit `tags` und/oder `knowledge_base_ids`. Eine ausdrücklich geleerte manuelle
Zuordnung bleibt nach einem Neustart leer.

**Original öffnen** verwendet einen authentifizierten Proxy mit PDF-Seitenbezug.
Auch Quellenangaben verlinken auf die Originalseite. PDF/PNG/JPEG können direkt
angezeigt werden; andere Formate werden ohne MIME-Sniffing heruntergeladen.
Die Vorschau verwendet die bei der Indexierung gespeicherten Seiten. **Indexierte
Abschnitte anzeigen** zeigt Chunk-/Seitengrenzen. Persönliche Zugriffsrechte gelten
für sämtliche Abrufe.

## Lokale OCR und optionales Docling

Das Backend-Image enthält Tesseract mit Englisch-/Deutsch-Daten und Poppler.
PDF-Text wird direkt gelesen; bildbasierte Seiten mit wenig/keinem Text sowie
PNG, JPEG, TIFF und BMP werden lokal erkannt. Seitenzahlen gemischter PDFs und
mehrseitiger Bilder bleiben erhalten. Die bisherigen Parser für Text, Markdown,
HTML, CSV, DOCX, XLSX und PPTX bleiben verfügbar. Es werden weder externe OCR-Dienste
kontaktiert noch Modelle automatisch heruntergeladen.

`OCR_ENABLED`, `OCR_LANGUAGES`, `OCR_TIMEOUT_SECONDS`, `OCR_MAX_PAGES`,
`OCR_MAX_PIXELS` begrenzen die Verarbeitung. Standard: aktiviert, `eng+deu`,
60 Sekunden je Werkzeugaufruf, 200 Seiten und 20 Millionen Eingabepixel;
PDF-Seiten werden auf maximal 4000 Pixel an der längsten Seite gerendert.
Nativ müssen Tesseract und Poppler im PATH liegen; alternativ
`TESSERACT_COMMAND`/`PDF_RENDER_COMMAND` setzen. Fehlende Werkzeuge und überschrittene
Grenzen erzeugen nachvollziehbare, erneut ausführbare Fehlerjobs.

Für komplexere Lesereihenfolgen, Layouts und Tabellen ausdrücklich
`PARSER_PROVIDER=docling`, `DOCLING_URL`, gegebenenfalls `DOCLING_API_KEY` und
Timeout setzen. Der Adapter verwendet die strukturierte Datei-Konvertierungs-API
von Docling Serve v1.21, erhält Seiten-/Tabellenbezüge und lehnt unvollständige
Konvertierungen ab. Bei Fehlern findet kein stiller Parserwechsel statt.

`deploy/compose.docling.yaml` liefert ein optionales, nicht veröffentlichtes
`docling`-Profil mit geprüftem Image-Tag `quay.io/docling-project/docling-serve:v1.21.0`.
Unter `DOCLING_MODELS_DIRECTORY` müssen passende lokale Modellartefakte bereits
vorliegen; die [offizielle Anleitung](https://github.com/docling-project/docling-serve)
beschreibt deren Einrichtung. Das Profil bindet sie schreibgeschützt unter `/models`
ein und deaktiviert Hub-Downloads, entfernte Modelldienste und die Docling-UI.
Danach beide Compose-Dateien mit `--profile docling` ausdrücklich verwenden.
Der Standardstack benötigt dieses Profil nicht. Der HTTP-Vertrag des Adapters
wird getestet; der optionale modellbasierte Docling-Dienst gehört nicht zur lokalen
Ende-zu-Ende-Abnahme. Die echte Tesseract-Abnahme verarbeitete generierte Scans und
ein gemischtes PDF ohne Netzwerkzugriff.

## Hintergrundjobs und Bedienbarkeit

Bibliotheksdateien und private Anhänge verwenden denselben persistenten Ablauf:
wartend → Verarbeitung → indexiert, fehlgeschlagen oder abgebrochen. Parsing,
Chunking und Embedding liefern Fortschritt. Doppelte Aufträge werden zusammengefasst;
gleichzeitige Änderungen an Tags/Zuordnungen bleiben erhalten. Wartende und laufende
Jobs lassen sich abbrechen und wiederholen. Unterbrochene Worker hinterlassen einen
wartenden Datensatz für den Wiederanlauf.

Der Chat wartet auf seine eigenen Anhänge und zeigt deren Indexierung. Fehlerhafte
Anhänge müssen wiederholt oder entfernt werden. Das Backend verweigert Fragen mit
unvollständigen Anhängen, statt ihre Belege still wegzulassen. Generierung,
Quellensynchronisation und Werkzeuge verwenden getrennte Frontend-Warteschlangen;
andere Chats und Leseoperationen bleiben bedienbar. Beim Chatwechsel bleibt der
andere Entwurf erhalten; Antworten werden im ursprünglichen Chat gespeichert.

## Quelleneinstellungen und Versionen

Unter **Quellen** lassen sich Verzeichnis, KBs, Aktivierung, Automatik, Intervall,
Ein-/Ausschlussmuster und Verhalten bei entfernten Dateien bearbeiten. Der Verlauf
zeigt Zeitpunkt, Ergebnis, Zähler und Fehler. Verzeichnisänderungen gelten beim
nächsten Lauf; geänderte Filter können bisherige Dateizuordnungen entfernen.
Im Servermodus gelten weiterhin Eigentümer und freigegebene Quellverzeichnisse.
NAS-/SMB-Verzeichnisse als schreibgeschützte lokale Containerpfade einbinden.

Jede Quellen-/Dateizuordnung speichert Hash, beigetragene KBs und Dateirevision.
Eine Änderung wird zuerst als neues unveränderliches Original vollständig indexiert,
danach wird die Zuordnung umgestellt. Fehler erhalten die bisherige funktionierende
Zuordnung. Identischer Inhalt wird nur innerhalb desselben Benutzers wiederverwendet;
mehrere Quellen behalten unabhängige Zuordnungen und KB-Beiträge.

Entfernen/Ersetzen einer Zuordnung löscht keine von anderen Quellen, manuellen
Zuordnungen oder gespeicherten Chat-Belegen benötigten Originale. Unreferenzierte,
quellenverwaltete Inhalte dürfen entfernt werden; historische referenzierte Originale
bleiben erhalten. **Dokumente behalten** übernimmt entfernte Quelleninhalte dauerhaft
in die Bibliothek. Das Löschen einer Quelle in der UI behält Dokumente; REST
`remove_documents=true` entfernt nur unreferenzierte Inhalte. Altbestände ohne
ausreichende Herkunftsdaten werden vorsichtig behalten. Gespeicherte Quellenzitate
in Chats werden nicht nachträglich umgeschrieben.

## Retrieval und gemessene Qualität

Die hybride Suche führt BM25 unabhängig von Dense-Treffern über **alle erlaubten
indexierten Abschnitte** aus und verbindet die Ranglisten mit gewichteter Reciprocal
Rank Fusion. Dadurch werden auch exakte Kennungen gefunden, die in den Dense-
Kandidaten fehlen. Optionales BM25-Reranking folgt nach der Zusammenführung.
Benutzerrechte, private Anhänge und ausgewählte KBs begrenzen beide Suchwege gleich.

`HYBRID_SEARCH=false` behält den bisherigen Standard. Aktivierung ist global oder
über Chat-Einstellungen möglich. `HYBRID_BM25_WEIGHT` steuert die Zusammenführung.
`RAG_MIN_SCORE` filtert Dense-Ähnlichkeit; die Stichwortsuche verlangt eine lexikalische
Übereinstimmung. `score_kind` unterscheidet Dense/BM25; `fusion_score` dient der
Sortierung. Diese Werte sind weder untereinander vergleichbar noch Konfidenz oder
Wahrscheinlichkeit. Parser-/Chunking-Änderungen wirken auf neue Indexierungen;
bestehende Dokumente bei Bedarf kontrolliert neu indexieren.

[Auswertung und Messwerte](eval/README.md) dokumentieren echte lokale Modellläufe
auf einem synthetischen deutsch-/englischsprachigen Bestand, einschließlich
Verbesserungen, Verschlechterungen, unbeantwortbarer Fragen und Quellenformatfehlern.
