# Modulo 2: Verifica Cataloghi Ufficiali (`src/catalog_checker`)

## Obiettivo
Verificare che gli statuti dei comuni in elenco siano presenti e aggiornati sia nel catalogo regionale sia nel catalogo nazionale (Ministero dell'Interno / DAIT).

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio Catalog Checker]) --> Load[Legge lista comuni, stato_download.json e URL cataloghi]
    Load --> RegCheck[Interroga Catalogo Regionale]
    RegCheck --> NatCheck[Interroga Catalogo Nazionale]
    NatCheck --> Compare[Confronta date/versioni con i file scaricati dai siti comunali]
    Compare --> Report[Genera report_cataloghi.json e CSV]
```

## Requisiti tecnici
- Gestire eventuali errori HTTP o cambiamenti di struttura delle pagine senza interrompere l'intero batch.
- Evidenziare discrepanze tra versione sul sito comunale, versione regionale e versione nazionale.
