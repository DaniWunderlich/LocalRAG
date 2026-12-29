# Wissensschnittstelle und MCP

[English](INTEGRATION.md) | [Anwendung einrichten](README.de.md)

Slice 7 stellt ausdrücklich freigegebene Bibliotheksinhalte als REST-v1-API und
lokalen MCP-Server bereit. Die Schnittstelle ist **standardmäßig deaktiviert**.
Sie verwendet den vorhandenen Dokumentbestand, Qdrant und Ollama. Private
Chat-Anhänge, Gesprächsverläufe, Assistenten und Quellverzeichnisse gehören nicht
zur Integrationsschnittstelle.

Mit [Serverkonten](SERVER.de.md) können persönliche Tokens REST und MCP für eigene
und benannt freigegebene KBs verwenden. Die statischen Tokens unten behalten ihre
separate globale KB-Liste. Das Frontend nutzt im Servermodus individuelle Sitzungen;
der interne Token bleibt ein Zugang für die Installationwartung.

## Zugriff einrichten

Behalte deine vorhandene `.env` und ergänze die neuen Werte aus `.env.example`.
Erzeuge für jede Rolle einen eigenen zufälligen Token, beispielsweise mit:

```sh
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Führe den Befehl für jeden Token erneut aus. Speichere die Werte ausschließlich
lokal, niemals im Repository oder in URLs. Tokens benötigen 32–512 ASCII-Zeichen
ohne Leerraum.

| Einstellung | Bedeutung |
|---|---|
| `KNOWLEDGE_SERVICE_ENABLED=true` | Integration aktivieren und bisherige Backend-Routen schützen |
| `INTERNAL_API_TOKEN` | Verwaltungs-/Gradio-Token; niemals an Integrationsclients weitergeben |
| `KNOWLEDGE_SERVICE_TOKEN` | Lesezugriff für REST und MCP |
| `KNOWLEDGE_SERVICE_WRITE_TOKEN` | Optionaler separater Token für REST-Indexierungsaufträge; leer deaktiviert diese Aufträge |
| `KNOWLEDGE_SERVICE_KB_IDS=[]` | JSON-Liste freigegebener KB-UUIDs; leer gibt nichts frei |
| `KNOWLEDGE_SERVICE_ALLOWED_HOSTS` | JSON-Liste erlaubter Hostnamen; Standard: localhost, 127.0.0.1, [::1], backend |
| `KNOWLEDGE_SERVICE_PORT=8000` | Lokaler Port im optionalen Compose-Override |

Alle Tokens müssen verschieden sein. Der Schreibtoken darf auch freigegebene
Inhalte lesen. Lesetokens dürfen weder indexieren noch die Verwaltungs-API
verwenden. Auch der Schreibtoken erlaubt keinen Zugriff auf private Chats oder
nicht freigegebene Dokumente. MCP stellt ausschließlich die sechs lesenden Tools
bereit, unabhängig vom verwendeten Integrationstoken.

Starte zunächst mit einer leeren KB-Liste. Die Verwaltungs-API
`GET /api/v1/knowledge-bases` liefert mit dem **internen** Token die KB-UUIDs.
Trage die gewünschten IDs beispielsweise als
`KNOWLEDGE_SERVICE_KB_IDS=["deine-echte-kb-uuid"]` ein und starte das Backend neu.

Im lokalen Modus mit aktivierter Integration benötigen bisherige Backend-Endpunkte, `/docs`,
`/redoc` und `/openapi.json` den internen Token. Gradio sendet ihn serverseitig;
er wird nicht im Browser-Sitzungszustand gespeichert. Health Checks bleiben ohne
Anmeldung erreichbar. Ohne Serverkonten und Integration bleibt der bisherige lokale
Einzelbenutzermodus verfügbar. Mit Serverkonten gelten die persönlichen Zugänge
und Rechte aus der [Server-Anleitung](SERVER.de.md).

## Lokal starten

Docker veröffentlicht die Integration nur mit dem zusätzlichen Override:

```sh
docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.knowledge.yaml -p localrag up -d --build --wait
```

Der Override ergänzt `127.0.0.1:8000`. Der normale Compose-Stack veröffentlicht
weiterhin nur die Browseroberfläche. Vorhandene Dokument-/Vektorvolumes und
Ollama-Einstellungen bleiben erhalten; die Schnittstelle lädt keine Modelle nach.

Für native Entwicklung in getrennten Terminals:
Qdrant und Ollama müssen unter den konfigurierten Adressen bereits erreichbar sein.

```sh
cd backend
uv run --env-file ../.env uvicorn rag.main:app --host 127.0.0.1 --port 8000
```

```sh
cd frontend
uv run --env-file ../.env uvicorn app:app --host 127.0.0.1 --port 8501
```

Die Voreinstellung ist für lokale Clients gedacht. Ein kontrollierter Reverse
Proxy benötigt HTTPS, den tatsächlichen Hostnamen in der Freigabeliste und eine
Weiterleitung des Authorization-Headers. Dieser Slice enthält keinen OAuth-Login,
keine Mehrbenutzerrechte und keine browserübergreifende CORS-Freigabe. Ein Token
erteilt Zugriff auf seinen gesamten konfigurierten Dienstumfang. Veröffentliche
das Backend nicht mit deaktivierter Wissensschnittstelle.

## REST v1

Sende bei jeder Anfrage `Authorization: Bearer <READ_TOKEN>`. Das ausschließlich
auf Integrationen begrenzte OpenAPI-Schema liegt unter
`http://127.0.0.1:8000/api/v1/knowledge/openapi.json` und benötigt ebenfalls den
Integrationstoken. Das vollständige Verwaltungsschema bleibt dem Betreiber vorbehalten.

Alle folgenden Pfade beginnen mit `/api/v1/knowledge`.

| Methode und Pfad | Ergebnis |
|---|---|
| `GET /knowledge-bases` | Freigegebene Wissensdatenbanken mit Dokumentzahlen |
| `GET /documents?offset=0&limit=100` | Sichtbare Dokumente und nächster Seitenoffset |
| `GET /documents?knowledge_base_ids=UUID` | Einschränkung auf eine freigegebene KB; Parameter für mehrere KBs wiederholen |
| `GET /documents/UUID` | Metadaten ohne Zugehörigkeiten zu nicht freigegebenen KBs |
| `GET /documents/UUID/content?offset=0&limit=20000` | Extrahierter Text mit Seiten-/Abschnittsinformationen und Zeichenoffset |
| `POST /search` | Relevante Textauszüge mit Dokument-/Seitenbezug und Ähnlichkeitswerten |
| `POST /ask` | Dokumentbasierte Antwort und tatsächlich verwendete Quellen |
| `POST /documents/UUID/index` | Indexierungsauftrag; benötigt Schreibtoken und JSON-Body `{}` |
| `GET /jobs/UUID` | Persistenter aktueller Indexierungsstatus; Job-ID ist die Dokument-ID |

Suche und Antworten akzeptieren `query`, optional `knowledge_base_ids` und
`top_k` (1–20). Ohne KB-Liste werden alle freigegebenen KBs durchsucht, mit einer
leeren Liste keine. `/ask` akzeptiert zusätzlich `model` und `temperature` (0–1).
Ein installiertes lokales Modell muss angegeben oder über `OLLAMA_CHAT_MODEL`
konfiguriert sein. Ohne passende Quellen gibt es einen Kontexthinweis und keinen
Rückgriff auf Allgemeinwissen. Ähnlichkeitswerte sind keine Wahrscheinlichkeiten.

```sh
curl --fail-with-body http://127.0.0.1:8000/api/v1/knowledge/search -H "Authorization: Bearer <READ_TOKEN>" -H "Content-Type: application/json" -d '{"query":"Wann ist die Veröffentlichung?","top_k":5}'
```

PowerShell:

```powershell
$headers = @{ Authorization = 'Bearer <READ_TOKEN>' }
$body = @{ query = 'Wann ist die Veröffentlichung?'; top_k = 5 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/knowledge/search -Headers $headers -ContentType application/json -Body $body
```

Dokumentlisten erlauben 1–500 Einträge, Inhaltsseiten 1–100000 Zeichen pro Anfrage.
Folge `next_offset`, bis der Wert null ist. Unbekannte und nicht freigegebene IDs
liefern beide 404. Fehler besitzen `detail` und `code`: 401 bei fehlendem/falschem
Token, 403 bei fehlendem Schreibrecht oder unerlaubtem Host/Origin, 404 bei
unsichtbaren Datensätzen, 409 bei geändertem Zugriff/Indexstatus und 422 bei
ungültigen Eingaben. Fehlertexte und Logs enthalten keine Tokens oder Dokumentinhalte.

Indexierungsanfragen verwenden vorhandene wartende, laufende oder fertige Jobs
wieder. Fehlgeschlagene oder abgebrochene Jobs werden wiederholt. Mit
`{"reindex":true}` ersetzt der Schreibtoken ausdrücklich einen vorhandenen Index.
Die vorhandene Hintergrundwarteschlange liefert `queued`, `processing`, `indexed`,
`failed` oder `cancelled`; frage den Job-Endpunkt entsprechend ab. Die ID bleibt
bei Wiederholungen gleich. Dies ist der aktuelle Jobstatus, kein Archiv aller
Indexierungsläufe. Während der Neuindexierung wird das Dokument vorübergehend
nicht durchsucht; das gespeicherte Original bleibt verfügbar.

## MCP

Streamable-HTTP-Endpunkt: **`http://127.0.0.1:8000/mcp`**.
Konfiguriere diese URL und `Authorization: Bearer <READ_TOKEN>` in deinem
MCP-Client. Das offizielle Python-SDK unterstützt aktuelle und ältere Clients;
ein eigener JSON-RPC-Dialekt oder ein stdio-Unterprozess ist nicht erforderlich.

| Tool | Funktion |
|---|---|
| `list_knowledge_bases` | Freigegebene KBs entdecken |
| `list_documents` | Sichtbare Dokumente seitenweise auflisten |
| `get_document_metadata` | Sichtbare Dokumentmetadaten lesen |
| `get_document` | Extrahierten Inhalt mit Seitenbezug lesen |
| `search_documents` | Quellen innerhalb der Freigabe suchen |
| `ask_knowledge_base` | Dokumentbasierte Frage mit Quellen beantworten |

Verbindungsfelder für Clients mit einer `mcpServers`-Konfiguration:

```json
{
  "mcpServers": {
    "localrag": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {"Authorization": "Bearer <READ_TOKEN>"}
    }
  }
}
```

Nutze in OpenCode, Hermes Agent oder anderen MCP-Clients die entsprechende
Remote-/HTTP-Einstellung. Das jeweilige Dateiformat kann abweichen; URL, Header,
Tools und serverseitiger KB-Umfang bleiben gleich. n8n und eigene Skripte können
REST nutzen. Ein vollständiges Python-MCP-Clientbeispiel steht im
[englischen Integrationsleitfaden](INTEGRATION.md#mcp). Halte Clientkonfigurationen
mit Tokens privat und behalte Quellenkennungen beim Weiterverwenden von Antworten.
