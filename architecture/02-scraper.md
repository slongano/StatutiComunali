# Modulo 2: Ricerca e Download Statuti e Regolamenti (`src/scraper`)

## Obiettivo
Accedere ai siti ufficiali dei comuni elencati in `config/comuni.csv` (colonna `url_sito_ufficiale`), individuare le pagine descrittive e scaricare lo Statuto Comunale vigente e i regolamenti attuativi sui referendum e sulla partecipazione popolare, salvando i file e i relativi metadati in formato JSON.

## Opzioni da riga di comando (CLI)
- `-d`, `--dry-run`: Naviga le pagine e individua i documenti e i metadati, mostra l'esito a schermo, ma non scarica i PDF né scrive file su disco.
- `-c`, `--continue-after-error`: In caso di errore di rete, documento mancante o file non valido su un comune, registra il dettaglio in `data/reports/scraper_error.log` e prosegue con i comuni successivi.
- `--comune <valore>`: Esegue lo scraper solo per il comune specificato (per `codice_istat` o nome/slug), utile per test mirati.
- `--force`: Forza il riscaricamento e la sovrascrittura dei file anche se già presenti localmente con lo stesso hash.

## Struttura di Output (`data/downloads/<slug>/`)
Per ogni comune viene creata una cartella nominata con lo `<slug>` normalizzato (senza codice ISTAT e senza sottocartelle):

```text
data/downloads/<slug>/
├── Statuto.pdf
├── Statuto.meta.json
├── <NomeUfficialeRegolamento>.pdf
└── <NomeUfficialeRegolamento>.meta.json
```

- **Convenzione nomi:**
  - Lo statuto viene sempre salvato come `Statuto.pdf` (o `Statuto.pdf.p7m` se firmato digitalmente) affiancato da `Statuto.meta.json`.
  - Ogni regolamento trovato viene salvato con il proprio titolo ufficiale sanitizzato per il filesystem (es. `Regolamento_sugli_istituti_di_partecipazione.pdf`) affiancato dal corrispondente `.meta.json`.
- **Struttura del file `.meta.json`:**
  - `codice_istat`, `comune`, `comunita_di_valle`, `slug`
  - `tipo_documento`: `"statuto"` oppure `"regolamento"`
  - `titolo_ufficiale`: titolo del documento così come riportato nella pagina o nel link
  - `pagina_scheda_url`: URL della pagina HTML descrittiva da cui è stato estratto il link
  - `file_url`: URL diretto del file scaricato
  - `data_ultima_modifica_pagina`: data di aggiornamento/modifica estratta dalla scheda HTML (se presente, altrimenti `null`)
  - `estremi_approvazione`: eventuali riferimenti a delibera/data di approvazione estratti dalla scheda HTML (se presenti, altrimenti `null`)
  - `lingua_rilevata`: `"it"`, `"bilingue_it_de"` o `"de"`
  - `data_download`: timestamp ISO 8601 del download
  - `hash_sha256`: impronta SHA-256 del file scaricato
  - `stato`: es. `"scaricato"`, `"aggiornato"`, `"invariato"`, `"mancante"`

## Strategia di Navigazione e Ricerca Documenti
1. **Gestione multilingua (Comuni bilingui / Alto Adige):**
   - Verificare se il portale offre una versione italiana (es. selettore lingua `ITA` o percorso `/it/`) e navigare prioritariamente quella.
   - Se un documento è disponibile solo con titolo in tedesco (es. *Gemeindesatzung*, *Verordnung über die Volksbefragung*), scaricarlo e verificare tramite estrazione del testo delle prime 10 pagine se il documento è bilingue (italiano/tedesco).
   - Segnalare nei metadati e nei log solo i documenti rilevati come esclusivamente tedeschi. Se il PDF non contiene testo estraibile sufficiente (ad esempio per copertine, loghi o pagine immagine), non trattare l'assenza di indicatori come anomalia: mantenere `lingua_rilevata: "it"` senza warning.
2. **Percorsi noti dei CMS istituzionali:**
   - Controllare innanzitutto le rotte standard dei portali **OpenCity Italia / Comunweb** (es. `/Amministrazione/Documenti-e-dati/Statuto`, `/Amministrazione/Documenti-e-dati/Regolamenti`, `/Amministrazione-Trasparente/Disposizioni-generali/Atti-generali`) e dei portali **RIS / Gem2Go** (es. `/Verordnungen`, `/Statut`). Le rotte speciali possono essere associate a uno specifico host in `settings.yaml`.
3. **Esplorazione mirata dei link interni:**
   - Dalle rotte note, seguire solo collegamenti diretti a schede o file che identificano chiaramente uno Statuto o un regolamento target, fino alla profondità `max_document_link_depth` (2 livelli per impostazione predefinita).
   - Non attraversare menu o sezioni generiche, inclusi l'albero di **Amministrazione Trasparente** e le sottosezioni di bandi e appalti. La rotta specifica `Disposizioni-generali/Atti-generali` resta controllata come percorso noto.
4. **Ricerca interna del portale:**
   - Se dopo i percorsi noti e gli eventuali collegamenti diretti manca ancora uno dei documenti, usare i form GET di ricerca interni presenti nelle pagine visitate e inviare le query configurate in `internal_search_queries`; non sostituire la ricerca con la scansione dei menu.
   - Aprire solo i risultati interni al dominio ufficiale che corrispondono al tipo di documento cercato e limitare il numero di pagine di risultato con `internal_search_max_results`.
5. **Individuazione dei documenti target:**
   - **Statuto:** cercare la pagina scheda o il link diretto relativo allo *Statuto Comunale* vigente (escludendo bozze, avvisi di avvio procedimento e statuti di enti distinti, come i corpi dei Vigili del Fuoco). Se sono trovati più candidati, selezionare quello dal titolo più specifico e salvare un solo statuto comunale.
   - **Regolamenti:** nella sezione regolamenti o atti generali, filtrare i documenti il cui titolo o descrizione contiene parole intere legate ai referendum o alla partecipazione popolare (`referendum`, `partecipazione`, `istituti di partecipazione`, `consultazione popolare`, `iniziativa popolare`, e relativi equivalenti tedeschi `Volksbefragung`, `Volksabstimmung`, `Bürgerbeteiligung`). Non considerare termini incorporati in altre parole (es. `compartecipazione`) né domande o documenti relativi a concorsi e selezioni pubbliche.
6. **Estrazione metadati dalla pagina scheda:**
   - Prima di scaricare il PDF, analizzare l'HTML della pagina descrittiva per estrarre eventuali date di ultima modifica, date di pubblicazione o estremi di approvazione consigliare.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio scraper]) --> Load[Legge config/settings.yaml e config/comuni.csv]
    Load --> CheckCol{Colonna url_sito_ufficiale<br/>presente?}
    CheckCol -- No --> ErrCol[Segnala di eseguire prima url_finder ed esce]
    CheckCol -- Sì --> Loop{Per ogni comune}

    Loop --> LangCheck[Verifica versione italiana del sito]
    LangCheck --> Nav[Controlla rotte note e link diretti alle schede documentali]
    Nav --> InternalSearch{Mancano documenti?}
    InternalSearch -- Sì --> SearchSite[Rileva e usa la ricerca interna del portale]
    InternalSearch -- No --> FindDocs[Cerca scheda/PDF Statuto e Regolamenti referendum]
    SearchSite --> FindDocs

    FindDocs --> Found{Documenti trovati?}
    Found -- No --> HandleErr[Gestione documento mancante / errore]
    Found -- Sì --> ParseMeta[Estrae metadati da pagina scheda HTML]

    ParseMeta --> DryCheck{Opzione -d attiva?}
    DryCheck -- Sì --> PrintDry[Stampa documenti e metadati individuati] --> Loop
    DryCheck -- No --> Download[Scarica PDF in data/downloads/slug/]

    Download --> LangPDF[Verifica lingua / bilinguismo nel PDF]
    LangPDF --> WriteMeta[Scrive Statuto.meta.json e Regolamento.meta.json]
    WriteMeta --> Loop

    HandleErr --> ContFlag{Opzione -c attiva?}
    ContFlag -- No --> Abort[Mostra errore leggibile ed esce]
    ContFlag -- Sì --> LogErr[Scrive in data/reports/scraper_error.log] --> Loop

    Loop -- Fine lista --> Summary[Genera scraper_summary.json e scraper_report.md] --> End([Fine])
```

## Report Umanamente Leggibile (`data/reports/scraper_report.md`)
Al termine dell'esecuzione (quando non è attivo `-d`), lo scraper genera automaticamente anche un report in formato Markdown (`data/reports/scraper_report.md`) pensato per la lettura umana, contenente:
- **Riepilogo statistico:** totale comuni analizzati, numero di statuti trovati, numero di regolamenti referendum trovati, numero di comuni con anomalie/errori.
- **Tabella riepilogativa per comune:** Comunità di Valle, Comune, esito Statuto (`✅`/`❌` con data ultima modifica se disponibile), esito Regolamento Referendum (`✅`/`❌` con titolo), e link cliccabile alla pagina web o al PDF locale.
