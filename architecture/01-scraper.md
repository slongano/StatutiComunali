# Modulo 1: Scraper Siti Comunali (`src/scraper`)

## Obiettivo
Cercare e scaricare dai siti istituzionali dei comuni lo Statuto Comunale vigente e i regolamenti attuativi relativi ai referendum e alla partecipazione popolare.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio Scraper]) --> Load[Legge lista comuni e settings.yaml]
    Load --> Loop{Per ogni comune}
    Loop --> Search[Cerca pagina Statuto / Regolamenti sul sito]
    Search --> Found{Documenti trovati?}
    Found -- Sì --> Download[Scarica PDF in data/downloads/codice_istat/]
    Found -- No --> LogMiss[Registra esito negativo]
    Download --> Meta[Salva metadati URL, data download, hash SHA256]
    Meta --> Loop
    LogMiss --> Loop
    Loop -- Fine lista --> SaveReport[Esporta stato_download.json]
```

## Requisiti tecnici
- Rispettare `delay_between_requests_sec` e `request_timeout_sec` da `config/settings.yaml`.
- Calcolare l'hash SHA-256 dei file scaricati per evitare duplicati o rilevare aggiornamenti.
