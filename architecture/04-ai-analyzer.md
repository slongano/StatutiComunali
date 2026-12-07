# Modulo 4: Analizzatore IA (`src/ai_analyzer`)

## Obiettivo
Analizzare con un modello di intelligenza artificiale i documenti scaricati dal Modulo 2 (e, se disponibili, quelli dei cataloghi del Modulo 3) per i comuni elencati in `config/comuni.csv`, producendo report strutturati e leggibili. Il tipo di analisi non è codificato nel programma ma definito in una **skill**: un file di istruzioni in linguaggio naturale che descrive cosa analizzare, come strutturare la risposta e quali criteri applicare.

## Opzioni da riga di comando (CLI)
- `--config <percorso>`: legge la configurazione IA (base URL, API key, modello, metodo, parametri) da un file dedicato invece che da `config/settings.yaml` + `.env`. Permette di mantenere più configurazioni (es. provider diversi, endpoint locali) in file separati. I valori da riga di comando hanno priorità su quelli del file.
- `--base-url <url>`: endpoint API da usare per la chiamata esplicita, senza passare da un file di configurazione.
- `--api-key <valore>`: API key per la chiamata esplicita. Sconsigliato sulla riga di comando (resta nella history della shell); preferire la variabile d'ambiente `AI_API_KEY` o il file `--config`.
- `--model <valore>`: modello IA da utilizzare. Se omesso, si usa `ai.model` in `config/settings.yaml`; se anch'esso vuoto, il programma termina con errore esplicito (nessun default implicito nel codice).
- `--method <valore>`: metodo di chiamata al modello (`openai` o `proprietary`, vedi [Chiamata al modello IA](#chiamata-al-modello-ia)). Permette di confrontare provider o modalità di invocazione senza modificare il codice.
- `--comune <valore>`: analizza solo il comune indicato (`codice_istat`, nome o `<slug>`). Se omesso, analizza tutti i comuni con documenti presenti in `data/downloads/`.
- `--skill <valore>`: percorso (relativo al progetto) del file skill da usare per l'analisi. Se omesso, si usa la skill predefinita configurata in `ai.default_skill`.
- `--no-history`: disabilita l'invio della history delle chiamate precedenti come contesto (di default la history può essere usata, vedi `ai.use_history` in `config/settings.yaml`).
- `--max-calls <numero>`: limite massimo di chiamate al modello per l'esecuzione (0 = nessun limite). Se omesso, si usa `ai.max_calls` in `config/settings.yaml`.
- `-c`, `--continue-after-error`: in caso di errore su un comune (documento illeggibile, chiamata IA fallita, risposta non parsabile), registra l'errore in `data/reports/ai_analyzer_error.log` e prosegue con i comuni successivi.
- `-d`, `--dry-run`: risolve i documenti e valida la configurazione (endpoint, API key, modello, metodo, skill) senza chiamare il modello IA né scrivere report.

## Skill di analisi
Una **skill** è un file Markdown in `skills/` (es. `skills/referendum-partecipazione.md`) contenente:
1. **Istruzioni di analisi**: cosa deve verificare il modello sui documenti.
2. **Formato di output atteso**: schema della risposta (tipicamente JSON con campi fissi) oppure struttura del report in Markdown.
3. **Criteri e soglie**: eventuali regole decisionali che il modello deve applicare.

Il programma non interpreta il contenuto della skill oltre a inserirla nel prompt di sistema; la validazione minima è l'esistenza del file e la sua leggibilità. Questo consente di aggiungere o modificare analisi senza toccare il codice, mantenendo i documenti di analisi versionati nel repository.

**Il contenuto della skill non va riprodotto in questa specifica o nel codice**: la descrizione di cosa analizza una skill vive nel file della skill stessa (o, se serve, in un eventuale file di descrizione a parte). Qui si documenta solo il contratto: percorso, come viene caricata e come viene inserita nel prompt.

La directory `skills/` non esiste ancora nel repository: va creata quando si implementa il modulo, con la prima skill al suo interno.

### Skill di riferimento: istituti di partecipazione e referendum
L'analisi iniziale è concentrata sugli **istituti di partecipazione popolare**, in particolare sui **referendum comunali**. La skill di riferimento è `skills/referendum-partecipazione.md`; il dettaglio di cosa verifica (coerenze cronologiche tra Statuto, Regolamento e legge regionale; aspetti procedurali del referendum) è documentato nel file della skill stessa, non in questa specifica.

Il programma, indipendentemente dalla skill, allega al contesto le **date di approvazione** disponibili (dai `.meta.json` e dal testo dei documenti) di Statuto e Regolamento, perché le verifiche di coerenza cronologica le richiedono.

## Chiamata al modello IA
Il programma non implementa SDK specifici di provider: la chiamata è definita in modo generico e il metodo di invocazione è selezionabile via `ai.method` (o `--method`).

### Metodi supportati (`ai.methods`)
- **`openai`** (default): API compatibile OpenAI (`POST /v1/chat/completions`). Copre sia i provider OpenAI sia qualsiasi endpoint compatibile (Azure OpenAI, OpenRouter, Groq, vLLM, Ollama, LM Studio, ecc.): basta cambiare `base_url`. È il metodo previsto per tutte le configurazioni standard.
- **`proprietary`**: provider con API non compatibile OpenAI, incapsulato in un adattatore dedicato nel codice (un adattatore per provider). Da usare solo se un provider non espone un'API compatibile OpenAI; ogni adattatore nuovo richiede una modifica al codice.

### Configurazione
La configurazione vive in `config/settings.yaml` (sezione `ai`) oppure in un file alternativo indicato con `--config`:
- `base_url`: endpoint API (obbligatorio per il metodo `openai`; vuoto nel YAML di default).
- `model`: modello da usare (nessun default implicito nel codice).
- `method`: `openai` o `proprietary`.
- `default_skill`: skill predefinita.
- `use_history`: se `true`, le chiamate includono la history delle conversazioni precedenti come contesto (es. per follow-up sullo stesso comune); se `false`, ogni chiamata è indipendente. Default: `false`.
- Parametri di generazione non segreti (es. `temperature`, `max_tokens`, `timeout_sec`).
- `max_calls`: limite massimo di chiamate al modello per esecuzione (0 = nessun limite); sovrascrivibile con `--max-calls`.

### Timeout, retry e limiti d'uso
- **Timeout**: ogni chiamata ha un timeout configurabile (`ai.timeout_sec`, default es. 120 s); alla scadenza la chiamata è considerata fallita.
- **Retry**: in caso di errore di rete o di risposta non parsabile, il programma ritenta una volta prima di registrare l'errore (con `-c` prosegue con il comune successivo). Il limite `max_calls` conta le chiamate effettive al modello, retry inclusi.
- **Limiti e costi**: `max_calls` limita il numero totale di chiamate al modello per esecuzione; al superamento il programma si ferma con errore esplicito (o, con `-c`, salta i comuni rimanenti registrando l'interruzione). Per ogni chiamata il log e il riepilogo finale riportano i token consumate (prompt, completion, totale) quando il provider li restituisce, così il costo è stimabile a posteriori.

**API key:** mai nel YAML né nel codice. Ordine di risoluzione: opzione `--api-key` (sconsigliata, resta nella shell history) → variabile d'ambiente `AI_API_KEY` (in `.env`) → campo `api_key` del file indicato con `--config`. In `--dry-run` la presenza della chiave viene solo verificata, senza chiamare il modello.

### Estrazione del contesto
- Il testo dei documenti viene estratto con le utility del Modulo 2 (stessi pattern per date ed estremi); i PDF troppo lunghi per il contesto del modello vengono analizzati per sezioni con sintesi progressiva, oppure il comune viene segnalato come `"contesto_eccessivo"` se la skill non lo consente.
- Al contesto vengono allegati i metadati disponibili (`.meta.json`: date di approvazione e di ultima modifica, estremi deliberativi) e, quando la skill li richiede, i riferimenti normativi configurabili (es. ultime modifiche alla legge regionale sull'ordinamento dei comuni) per le verifiche di coerenza cronologica.
- Ogni chiamata registra nel log il comune, il modello, il metodo e l'esito (successo/errore), senza loggare il contenuto integrale dei documenti.

## Struttura di Output
Per ogni comune analizzato, in `data/reports/ai_analysis/<slug>/`:
```text
data/reports/ai_analysis/<slug>/
├── <skill>_<data>.json    # Risposta strutturata del modello (se la skill richiede JSON)
└── <skill>_<data>.md      # Report leggibile dell'analisi
```
In `data/reports/`:
- **`ai_analysis_summary.json`:** riepilogo strutturato per comune (skill usata, modello, metodo, esito, token consumati, eventuali errori).
- **`ai_analysis_report.md`:** report aggregato con tabella per comune e sintesi dei risultati per skill.

### Validazione della risposta
Se la skill richiede una risposta JSON con schema fisso, il programma valida la risposta del modello rispetto allo schema atteso (campi presenti, tipi coerenti). In caso di JSON non valido o schema non rispettato:
1. Un tentativo di correzione: si ritenta la chiamata chiedendo al modello di riformulare la risposta secondo lo schema (retry unico, già previsto sopra).
2. Se la correzione fallisce, il comune viene registrato come errore (`risposta_non_parsabile`) nel log e nel summary; con `-c` si prosegue con il comune successivo.

Il testo integrale della risposta non valida non viene loggato; nel summary si registra solo l'esito e il motivo.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio ai_analyzer]) --> Args[Parse CLI: config, model, method, comune, skill]
    Args --> Validate{Configurazione valida?}
    Validate -- No --> Fail[Errore esplicito: endpoint/API key/modello/metodo/skill mancanti]
    Validate -- Sì --> Discover[Individua comuni e documenti in data/downloads]
    Discover --> SkillLoad[Carica il file skill e ne verifica la leggibilità]
    SkillLoad --> Loop{Per ogni comune}

    Loop --> Extract[Estrae il testo dei documenti con le utility del Modulo 2]
    Extract --> BuildPrompt[Costruisce prompt: skill + testo documento + metadati]
    BuildPrompt --> Call[Chiama il modello: metodo --method verso base_url/modello]
    Call --> Parse{Risposta parsabile secondo la skill?}
    Parse -- Sì --> Save[Salva JSON e/o Markdown in data/reports/ai_analysis/slug/]
    Parse -- No --> RetryError[Riprova una volta; se fallisce registra errore e prosegue con -c]
    Save --> Loop
    RetryError --> Loop
    Loop -- Limite max_calls superato --> Stop[Stop: errore esplicito o, con -c, salta i comuni rimanenti]

    Loop -- Fine lista --> Summary[Genera ai_analysis_summary.json e ai_analysis_report.md con token consumati] --> End([Fine])
```