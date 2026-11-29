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

## Workflow con Agenti IA
1. Aggiorna prima la specifica in `architecture/` se cambiano requisiti o flussi dati.
2. Chiedi all'agente IA di implementare il codice facendo riferimento esplicito al file in `architecture/`.
3. Verifica i test in `tests/` prima di fare commit.
