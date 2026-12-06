# Modulo 3: Verifica Cataloghi Ufficiali Regionale e Nazionale (`src/catalog_checker`)

## Obiettivo
Verificare che gli Statuti Comunali (e, ove previsto, i regolamenti attuativi sui referendum) dei comuni elencati in `config/comuni.csv` siano presenti e aggiornati sia nella raccolta ufficiale della Regione autonoma Trentino-Alto Adige/Südtirol sia nella Raccolta Ufficiale degli Statuti del Ministero dell'Interno (DAIT), salvando localmente i documenti dei cataloghi per consentire analisi offline.

Il controllo confronta sempre la versione dei cataloghi con quella **effettivamente presente sul sito del comune** (Modulo 2): lo stato atteso è che il catalogo contenga la stessa versione. Un catalogo più vecchio è un esito ordinario da segnalare; un catalogo più nuovo del sito comunale è un'anomalia inattesa (il sito comunale dovrebbe essere la fonte più aggiornata) e va segnalata come tale.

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
Per ogni comune, il programma confronta i documenti dei cataloghi con lo `Statuto.pdf` (e i regolamenti) scaricati dal sito istituzionale del comune (Modulo 2). Il confronto avviene per ciascun catalogo in modo indipendente, secondo questa sequenza:

1. **Presenza:** verifica se il comune è censito nel catalogo regionale (Statuto e Regolamento) e nel catalogo nazionale (Statuto).
2. **Confronto binario (hash):** confronta l'hash `SHA-256` del PDF del catalogo con quello di `Statuto.pdf` locale. Hash identici ⇒ stato `"allineato"` senza ulteriori analisi.
3. **Confronto testuale (quando gli hash differiscono):** estrae il testo delle prime pagine del PDF (riutilizzando le utility del Modulo 2) e normalizza il testo (minuscolo, accenti e spazi ridotti) per confrontare il contenuto anziché l'impaginazione:
   - **Date di approvazione/modifica:** individua nel testo le date di approvazione e di ultima modifica (stessi pattern del Modulo 2, incluse le etichette in tedesco) e le confronta tra versione del catalogo e versione comunale.
   - **Estremi di approvazione:** confronta i riferimenti deliberativi (numero e data di delibera) menzionati nelle prime pagine.
   - **Somiglianza del testo:** calcola un indice di somiglianza sul testo normalizzato per distinguere la stessa versione con diversa scansione/impaginazione da versioni di contenuto diverso.
4. **Note ufficiali del catalogo:** rileva eventuali note di mancato aggiornamento sul portale DAIT (es. *"in attesa di aggiornamento"*) e le riporta nel report senza trattarle come errore tecnico.
5. **Classificazione dello stato per ciascun catalogo:**

| Stato | Significato |
| --- | --- |
| `"allineato"` | Hash identici, oppure contenuto testuale e date di approvazione coincidenti (differenza solo di scansione/impaginazione). |
| `"non_aggiornato"` | Il catalogo contiene una versione **più vecchia** di quella sul sito comunale (data di approvazione precedente, oppure testo che non corrisponde a nessuna versione più recente nota). Esito ordinario: segnalare nel report indicando la data del catalogo e quella comunale. |
| `"catalogo_piu_nuovo"` | Il catalogo contiene una versione **più nuova** di quella sul sito comunale. È un'anomalia inattesa (il sito comunale dovrebbe essere la fonte più aggiornata): segnalare esplicitamente nel report come caso da verificare, senza classificare il sito comunale come carente. |
| `"presente_solo_su_catalogo"` | Il documento è presente nel catalogo ma manca localmente `Statuto.pdf` (Modulo 2 non l'ha reperito): il confronto non è possibile, segnalare la presenza sul catalogo. |
| `"mancante"` | Il comune o il documento non è censito nel catalogo. |
| `"non_confrontabile"` | Impossibile stabilire il confronto (PDF non leggibile, testo non estraibile, date non rilevabili su entrambe le versioni): registrare l'esito senza classificare il catalogo come aggiornato o vecchio. |

- Il confronto non deve mai sovrascrivere o modificare i file scaricati dal sito comunale: i documenti dei cataloghi sono solo copie di verifica.
- Se il Modulo 2 non ha prodotto `Statuto.meta.json` per il comune, il controllo lo segnala e procede con i soli documenti dei cataloghi, classificando lo statuto come `"presente_solo_su_catalogo"` o `"non_confrontabile"`.

## Report Umanamente Leggibile e Dati Strutturati
Al termine dell'esecuzione (se non è attivo `-d`), vengono generati in `data/reports/`:
- **`catalog_check_summary.json`:** riepilogo strutturato per comune con URL delle schede sui cataloghi, hash, date rilevate e stato di allineamento per catalogo.
- **`catalog_check_report.md`:** report Markdown leggibile con statistiche aggregate e tabella per comune che mostra lo stato sul sito comunale, sul catalogo regionale (Statuto + Regolamento) e sul catalogo nazionale (Statuto). Gli stati `"non_aggiornato"` e `"catalogo_piu_nuovo"` sono evidenziati con il dettaglio delle date confrontate; i casi `"catalogo_piu_nuovo"` sono elencati separatamente come anomalie da verificare.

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

    NatDocs --> Compare[Confronta hash SHA-256 con Statuto.pdf comunale]
    Compare --> HashMatch{Hash identici?}
    HashMatch -- Sì --> Aligned[Stato: allineato]
    HashMatch -- No --> TextCompare[Confronta testo, date di approvazione ed estremi]
    TextCompare --> Classify{Esito confronto}
    Classify -- Stessa versione --> Aligned
    Classify -- Catalogo più vecchio --> Older[Stato: non_aggiornato]
    Classify -- Catalogo più nuovo --> Newer[Stato: catalogo_piu_nuovo - anomalia da verificare]
    Classify -- Indeterminato --> Unknown[Stato: non_confrontabile]

    Aligned --> DryCheck{Opzione -d attiva?}
    Older --> DryCheck
    Newer --> DryCheck
    Unknown --> DryCheck
    DryCheck -- Sì --> PrintDry[Stampa esito confronto senza salvare] --> Loop
    DryCheck -- No --> SaveFiles[Salva PDF e .meta.json in data/downloads/slug/] --> Loop

    Loop -- Fine lista --> FinalDry{Opzione -d attiva?}
    FinalDry -- Sì --> EndDry([Fine dry-run])
    FinalDry -- No --> Reports[Genera catalog_check_summary.json e catalog_check_report.md] --> End([Fine])
```