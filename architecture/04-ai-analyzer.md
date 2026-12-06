# Modulo 4: Analizzatore IA (`src/ai_analyzer`)

## Obiettivo
Analizzare con un modello di intelligenza artificiale i documenti scaricati dal Modulo 2 (e, se disponibili, quelli dei cataloghi del Modulo 3) per i comuni elencati in `config/comuni.csv`, producendo report strutturati e leggibili. Il tipo di analisi non è codificato nel programma ma definito in una **skill**: un file di istruzioni in linguaggio naturale che descrive cosa analizzare, come strutturare la risposta e quali criteri applicare.

## Opzioni da riga di comando (CLI)
- `--model <valore>`: modello IA da utilizzare. Se omesso, si usa `ai.model` in `config/settings.yaml`; se anch'esso vuoto, il programma termina con errore esplicito (nessun default implicito nel codice).
- `--method <valore>`: metodo di chiamata al modello (provider/endpoint configurato in `config/settings.yaml`, sezione `ai.methods`). Permette di confrontare provider o modalità di invocazione senza modificare il codice.
- `--comune <valore>`: analizza solo il comune indicato (`codice_istat`, nome o `<slug>`). Se omesso, analizza tutti i comuni con documenti presenti in `data/downloads/`.
- `--skill <valore>`: percorso (relativo al progetto) del file skill da usare per l'analisi. Se omesso, si usa la skill predefinita configurata in `ai.default_skill`.
- `-c`, `--continue-after-error`: in caso di errore su un comune (documento illeggibile, chiamata IA fallita, risposta non parsabile), registra l'errore in `data/reports/ai_analyzer_error.log` e prosegue con i comuni successivi.
- `-d`, `--dry-run`: risolve i documenti e valida la configurazione (modello, metodo, skill) senza chiamare il modello IA né scrivere report.

## Skill di analisi
Una **skill** è un file Markdown in `skills/` (es. `skills/statuto-conformita.md`) contenente:
1. **Istruzioni di analisi**: cosa deve verificare il modello sui documenti (es. conformità statutaria, presenza di istituti di partecipazione popolare, qualità del testo estratto).
2. **Formato di output atteso**: schema della risposta (tipicamente JSON con campi fissi) oppure struttura del report in Markdown.
3. **Criteri e soglie**: eventuali regole decisionali che il modello deve applicare.

Il programma non interpreta il contenuto della skill oltre a inserirla nel prompt di sistema; la validazione minima è l'esistenza del file e la sua leggibilità. Questo consente di aggiungere o modificare analisi senza toccare il codice, mantenendo i documenti di analisi versionati nel repository.

## Chiamata al modello IA
- La configurazione del provider e dei metodi di chiamata vive in `config/settings.yaml` (sezione `ai`): `provider`, `model`, `default_skill` e `methods` (per ogni metodo: tipo di endpoint, parametri non segreti). Chiavi API e segreti esclusivamente in `.env`, mai nel YAML né nel codice.
- Il testo dei documenti viene estratto con le utility del Modulo 2 (stessi pattern per date ed estremi); i PDF troppo lunghi per il contesto del modello vengono analizzati per sezioni con sintesi progressiva, oppure il comune viene segnalato come `"contesto_eccessivo"` se la skill non lo consente.
- Ogni chiamata registra nel log il comune, il modello, il metodo e l'esito (successo/errore), senza loggare il contenuto integrale dei documenti.

## Struttura di Output
Per ogni comune analizzato, in `data/reports/ai_analysis/<slug>/`:
```text
data/reports/ai_analysis/<slug>/
├── <skill>_<data>.json    # Risposta strutturata del modello (se la skill richiede JSON)
└── <skill>_<data>.md      # Report leggibile dell'analisi
```
In `data/reports/`:
- **`ai_analysis_summary.json`:** riepilogo strutturato per comune (skill usata, modello, metodo, esito, eventuali errori).
- **`ai_analysis_report.md`:** report aggregato con tabella per comune e sintesi dei risultati per skill.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio ai_analyzer]) --> Args[Parse CLI: model, method, comune, skill]
    Args --> Validate{Configurazione valida?}
    Validate -- No --> Fail[Errore esplicito: modello/metodo/skill mancanti]
    Validate -- Sì --> Discover[Individua comuni e documenti in data/downloads]
    Discover --> SkillLoad[Carica il file skill e ne verifica la leggibilità]
    SkillLoad --> Loop{Per ogni comune}

    Loop --> Extract[Estrae il testo dei documenti con le utility del Modulo 2]
    Extract --> BuildPrompt[Costruisce prompt: skill + testo documento + metadati]
    BuildPrompt --> Call[Chiama il modello con --method verso --model]
    Call --> Parse{Risposta parsabile secondo la skill?}
    Parse -- Sì --> Save[Salva JSON e/o Markdown in data/reports/ai_analysis/slug/]
    Parse -- No --> RetryError[Riprova una volta; se fallisce registra errore e prosegue con -c]
    Save --> Loop
    RetryError --> Loop

    Loop -- Fine lista --> Summary[Genera ai_analysis_summary.json e ai_analysis_report.md] --> End([Fine])
```