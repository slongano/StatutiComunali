# Modulo 3: Analisi Contenuti con IA (`src/ai_analyzer`)

## Obiettivo
Estrarre il testo da statuti e regolamenti scaricati e utilizzare un modello LLM per verificare la presenza e le caratteristiche delle norme sui referendum comunali.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio AI Analyzer]) --> Load[Legge PDF da data/downloads/ e settings.yaml]
    Load --> Extract[Estrae testo dal PDF]
    Extract --> Chunk[Suddivide o filtra sezioni rilevanti sui referendum]
    Chunk --> LLM[Invia prompt strutturato al provider IA]
    LLM --> Parse[Valida risposta JSON strutturata]
    Parse --> Save[Salva risultati in data/reports/analisi_ia.json]
```

## Requisiti tecnici
- Richiedere al modello IA output strutturato (JSON) con citazione degli articoli di riferimento trovati nel testo.
- Leggere le API key esclusivamente da variabili d'ambiente (`.env`).
