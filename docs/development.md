# Guida allo Sviluppo

## Organizzazione del Repository
- `architecture/`: Specifiche tecniche e diagrammi Mermaid usati come riferimento per gli agenti IA.
- `config/`: File di configurazione YAML (`settings.example.yaml` è versionato, `settings.yaml` contiene le impostazioni locali).
- `docs/`: Documentazione per utenti e sviluppatori.
- `src/`: Codice sorgente diviso in `common` e nei tre programmi indipendenti (`scraper`, `catalog_checker`, `ai_analyzer`).
- `data/`: Cartella locale (ignorata da Git) per file di input, PDF scaricati e report.

## Setup Ambiente Locale (Ubuntu)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Per verificare la conformità PDF/A installa [veraPDF](https://docs.verapdf.org/install/) e rendi il comando `verapdf` disponibile nel `PATH`. Se il validator non è disponibile o non restituisce un esito, lo scraper conserva comunque il documento e registra un warning di verifica non eseguita.

Gli allegati `.doc` e `.docx` vengono conservati nel formato originale; lo scraper registra un warning perché non sono PDF e non possono essere verificati rispetto a PDF/A.

Quando lo stesso documento è disponibile sia come PDF sia come file `.p7m` firmato, lo scraper preferisce il PDF e non scarica il `.p7m`. Il `.p7m` può servire solo per la verifica della firma digitale, che richiede software dedicato in locale (ad esempio un verificatore CAd) e non è eseguita dallo scraper.

## Workflow con Agenti IA
1. Aggiorna prima la specifica in `architecture/` se cambiano requisiti o flussi dati.
2. Chiedi all'agente IA di implementare il codice facendo riferimento esplicito al file in `architecture/`.
3. Verifica i test in `tests/` prima di fare commit.
