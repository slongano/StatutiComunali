# Architettura Generale - Statuti Comunali

## Scopo del sistema
Il sistema verifica l'adempimento normativo sulla pubblicazione degli Statuti Comunali e dei regolamenti attuativi sui referendum, analizzandone infine i contenuti tramite Intelligenza Artificiale.

## Flusso dei dati tra i 3 programmi

```mermaid
flowchart LR
    A[Lista Comuni<br/>data/input/comuni.csv] --> B[1. Scraper<br/>src/scraper]
    C[Configurazione<br/>config/settings.yaml] --> B
    C --> D[2. Catalog Checker<br/>src/catalog_checker]
    C --> E[3. AI Analyzer<br/>src/ai_analyzer]
    B --> F[(PDF Scaricati &<br/>Metadati JSON)]
    F --> D
    F --> E
    D --> G[Report Cataloghi<br/>data/reports/]
    E --> H[Report Analisi IA<br/>data/reports/]
```

## Principi architetturali
- **Indipendenza dei moduli:** Ogni programma in `src/` deve poter essere eseguito da riga di comando in modo autonomo.
- **Scambio dati standard:** I moduli comunicano tramite file strutturati (JSON/CSV) salvati in `data/`.
- **Configurazione centralizzata:** Nessun URL o percorso va scritto nel codice; tutto viene letto tramite `src/common/config.py`.
