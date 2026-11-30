# Modulo 3: Verifica Cataloghi Ufficiali Regionale e Nazionale (`src/catalog_checker`)

## Obiettivo
Verificare che gli Statuti Comunali (e, ove previsto, i regolamenti attuativi sui referendum) dei comuni elencati in `config/comuni.csv` siano presenti e aggiornati sia nella raccolta ufficiale della Regione autonoma Trentino-Alto Adige/Südtirol sia nella Raccolta Ufficiale degli Statuti del Ministero dell'Interno (DAIT), salvando localmente i documenti dei cataloghi per consentire analisi offline.

## Opzioni da riga di comando (CLI)
- `-d`, `--dry-run`: Interroga i cataloghi e verifica presenza e corrispondenza, ma non salva PDF, metadati o report su disco.
- `-c`, `--continue-after-error`: In caso di errore di rete, pagina non trovata o anomalia su un comune, registra l'errore in `data/reports/catalog_check_error.log` e prosegue con i comuni successivi.
- `--comune <valore>`: Esegue il controllo solo per il comune indicato (`codice_istat`, nome o `<slug>`).
- `--force`: Forza il riscaricamento dei documenti dai cataloghi anche se già presenti localmente.

## Fonti Ufficiali da Interrogare
1. **Raccolta Regionale (TAA):** `https://regione.taa.it` (configurata in `catalogs.regional_url`).
   - Struttura paginata basata su OpenCity, suddivisa nelle due sezioni *Comuni Provincia di Trento* e *Comuni Provincia di Bolzano*.
   - Ogni comune dispone di una scheda dedicata che riporta i link a **Statuto**, **Regolamento** (se presente) e altri atti fondamentali.
2. **Raccolta Nazionale (Ministero dell'Interno / DAIT):** `https://interno.gov.it` (configurata in `catalogs.national_url`).
   - Struttura paginata con filtri per regione (`TRENTINO-ALTO ADIGE`), tipologia ente (`Comune`) e ricerca per nome ente.
   - Contiene gli **Statuti** (non i regolamenti) ed eventuali note ufficiali sullo stato dell'atto (es. *"Acquisito in data anteriore all'entrata in vigore della L. 265/99, ed in attesa di aggiornamento"*).

## Struttura di Output (`data/downloads/<slug>/`)
I documenti recuperati dai due cataloghi vengono salvati nella stessa cartella del comune (accanto a `Statuto.pdf` e `<NomeRegolamento>.pdf` scaricati dal sito comunale) con prefissi distintivi e relativi `.meta.json`:

```text
data/downloads/<slug>/
├── Statuto.pdf                          # (dal sito comunale - Modulo 2)
├── Statuto.meta.json
├── Statuto_regione.pdf                  # Statuto dalla raccolta regionale TAA
├── Statuto_regione.meta.json
├── Regolamento_regione_<Titolo>.pdf     # Eventuale regolamento dalla raccolta regionale TAA
├── Regolamento_regione_<Titolo>.meta.json
├── Statuto_nazionale.pdf                # Statuto dalla raccolta nazionale DAIT
└── Statuto_nazionale.meta.json
```

## Criteri di Verifica Aggiornamento e Confronto
Per ogni comune, il programma confronta i documenti dei cataloghi con lo `Statuto.pdf` (e i regolamenti) scaricati dal sito istituzionale del comune (Modulo 2):
1. **Presenza:** verifica se il comune è censito nel catalogo regionale (Statuto e Regolamento) e nel catalogo nazionale (Statuto).
2. **Confronto versione / aggiornamento:**
   - Confronta l'hash `SHA-256` del PDF del catalogo con quello di `Statuto.pdf` locale.
   - Se gli hash differiscono (es. diversa scansione o impaginazione), confronta le date/estremi di approvazione estratti dalla scheda del catalogo o dalle prime pagine del testo PDF, oltre a rilevare eventuali note di mancato aggiornamento sul portale DAIT.
   - Classifica lo stato per ciascun catalogo in: `"allineato"`, `"non_aggiornato"`, `"presente_solo_su_catalogo"`, `"mancante"`.

## Report Umanamente Leggibile e Dati Strutturati
Al termine dell'esecuzione (se non è attivo `-d`), vengono generati in `data/reports/`:
- **`catalog_check_summary.json`:** riepilogo strutturato per comune con URL delle schede sui cataloghi, hash, date rilevate e stato di allineamento.
- **`catalog_check_report.md`:** report Markdown leggibile con statistiche aggregate e tabella per comune che mostra lo stato sul sito comunale, sul catalogo regionale (Statuto + Regolamento) e sul catalogo nazionale (Statuto).

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio catalog_checker]) --> Load[Legge settings.yaml, comuni.csv e meta locali]
    Load --> FetchRegIndex[Indicizza pagine elenco Comuni TN/BZ su regione.taa.it]
    FetchRegIndex --> FetchNatIndex[Indicizza elenco Comuni TAA su dait.interno.gov.it]
    FetchNatIndex --> Loop{Per ogni comune}

    Loop --> CheckReg[Apre scheda comune su Regione TAA]
    CheckReg --> RegDocs[Scarica Statuto_regione.pdf ed eventuali Regolamenti]
    RegDocs --> CheckNat[Apre scheda comune su DAIT Nazionale]
    CheckNat --> NatDocs[Scarica Statuto_nazionale.pdf e legge note stato]

    NatDocs --> Compare[Confronta hash SHA-256 e date con Statuto.pdf comunale]
    Compare --> DryCheck{Opzione -d attiva?}
    DryCheck -- Sì --> PrintDry[Stampa esito confronto senza salvare] --> Loop
    DryCheck -- No --> SaveFiles[Salva PDF e .meta.json in data/downloads/slug/] --> Loop

    Loop -- Fine lista --> FinalDry{Opzione -d attiva?}
    FinalDry -- Sì --> EndDry([Fine dry-run])
    FinalDry -- No --> Reports[Genera catalog_check_summary.json e catalog_check_report.md] --> End([Fine])
```
