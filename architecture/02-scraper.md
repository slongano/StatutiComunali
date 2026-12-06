# Modulo 2: Ricerca e Download Statuti e Regolamenti (`src/scraper`)

## Obiettivo
Accedere ai siti ufficiali dei comuni elencati in `config/comuni.csv` (colonna `url_sito_ufficiale`), individuare le pagine descrittive e scaricare lo Statuto Comunale vigente e i regolamenti attuativi sui referendum e sulla partecipazione popolare, salvando i file e i relativi metadati in formato JSON.

Questa specifica descrive contratti e comportamenti attesi indipendentemente dal linguaggio o dal framework usato per implementarli. Una nuova implementazione deve preservare le fasi di ricerca e verifica, gli esiti e le distinzioni tra errori e anomalie qui definite; i dettagli CLI e di configurazione indicano l'interfaccia attualmente adottata dal progetto.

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
  - **Preferenza PDF sul `.p7m`:** quando lo stesso documento è disponibile sia come PDF sia come file `.p7m` firmato, lo scraper cerca e conserva il PDF e scarta il `.p7m`. Il `.p7m` può essere usato al massimo per la verifica della firma digitale, attività che richiede software dedicato in locale (ad esempio un verificatore CAd) e non è eseguita dallo scraper.
  - Ogni regolamento trovato viene salvato con il proprio titolo ufficiale sanitizzato per il filesystem (es. `Regolamento_sugli_istituti_di_partecipazione.pdf`) affiancato dal corrispondente `.meta.json`.
  - Gli allegati `.doc` e `.docx` vengono salvati nel formato originale; il log segnala che non sono PDF e che la verifica PDF/A non è applicabile.
  - I PDF e i PDF contenuti in file `.p7m` sono verificati con veraPDF; il risultato (`conforme`, `non_conforme` o `non_verificabile`) e gli eventuali warning sono riportati nei metadati e nel report.
- **Controllo PDF/A:** il comando configurato in `pdfa_validator_command` deve essere disponibile nel `PATH`. La validazione usa il profilo automatico veraPDF; se il comando manca o non produce un esito, il download continua e viene registrato un warning.
- **Struttura del file `.meta.json`:**
  - `codice_istat`, `comune`, `comunita_di_valle`, `slug`
  - `tipo_documento`: `"statuto"` oppure `"regolamento"`
  - `titolo_ufficiale`: titolo del documento così come riportato nella pagina o nel link
  - `pagina_scheda_url`: URL della pagina HTML descrittiva da cui è stato estratto il link
  - `file_url`: URL diretto del file scaricato
  - `data_ultima_modifica_pagina`: data di aggiornamento/modifica estratta dalla scheda HTML (se presente, altrimenti `null`)
  - `estremi_approvazione`: eventuali riferimenti a delibera/data di approvazione estratti dalla scheda HTML (se presenti, altrimenti `null`)
  - `lingua_rilevata`: `"it"`, `"bilingue_it_de"` o `"de"`
  - `validazione_pdfa`: `"conforme"`, `"non_conforme"`, `"non_verificabile"` oppure `"non_applicabile"` per i file non PDF
  - `testo_ricercabile`: `true`/`false` per i PDF, `null` per i file non PDF
  - `anomalie`: elenco degli avvisi su lingua, leggibilità e formato, se presenti
  - `data_download`: timestamp ISO 8601 del download
  - `hash_sha256`: impronta SHA-256 del file scaricato
  - `stato`: es. `"scaricato"`, `"aggiornato"`, `"invariato"`, `"mancante"`

## Strategia di Navigazione e Ricerca Documenti
1. **Gestione multilingua (Comuni bilingui / Alto Adige):**
   - Verificare se il portale offre una versione italiana (es. selettore lingua `ITA` o percorso `/it/`) e navigare prioritariamente quella.
   - Se un documento è disponibile solo con titolo in tedesco (es. *Gemeindesatzung*, *Verordnung über die Volksbefragung*), scaricarlo e verificare tramite estrazione del testo delle prime 10 pagine se il documento è bilingue (italiano/tedesco).
   - Segnalare nei metadati e nei log solo i documenti rilevati come esclusivamente tedeschi. L'assenza di indicatori linguistici nel testo iniziale non è, da sola, un'anomalia: mantenere `lingua_rilevata: "it"` senza warning. Controllare inoltre se almeno una pagina contiene testo estraibile; se nessuna lo contiene, segnalare una possibile scansione senza OCR come anomalia di leggibilità, senza concludere che il documento sia certamente una scansione.
2. **Percorsi noti dei CMS istituzionali:**
   - Dopo la ricerca interna dalla homepage, usare come fallback le rotte standard dei portali **OpenCity Italia / Comunweb** (es. `/Amministrazione/Documenti-e-dati/Statuto`, `/Amministrazione/Documenti-e-dati/Regolamenti`) e dei portali **RIS / Gem2Go** (es. `/Verordnungen`, `/Statut`). Le rotte speciali possono essere associate a uno specifico host in `settings.yaml`.
   - La rotta **Amministrazione Trasparente → Disposizioni generali → Atti generali** ha anche una funzione di verifica obbligatoria: visitarla sempre, anche quando la ricerca interna ha già trovato entrambi i documenti. Se un documento manca dopo la ricerca, la stessa visita concorre anche al suo reperimento.
   - Per i portali che rimandano a **Maggioli J-CityGov** (`trasparenza-valutazione-merito.it`), seguire solo i collegamenti documentali pertinenti e configurati come host fidati; la navigazione supporta griglie documentali caricate in iframe e URL di download letterali o codificati con `atob()` negli attributi JavaScript.
   - Se manca un documento, usare anche la ricerca globale J-CityGov tramite il servizio JSON del portale, ricavando token di sessione e identificativi dalla pagina visitata; limitare la ricerca agli host fidati che corrispondono a `maggioli_search.host_suffix` e aprire solo risultati il cui titolo identifica lo statuto o il regolamento atteso.
   - I portali secondari o i CMS non standard possono essere configurati per singolo comune in `additional_entrypoints`; questi host devono essere dichiarati tra quelli fidati. Se il sito ufficiale non è raggiungibile, lo scraper può proseguire dagli entrypoint secondari configurati.
3. **Esplorazione mirata dei link interni:**
   - Dopo aver interrogato la ricerca interna presente nella homepage per lo statuto e per il regolamento, seguire solo collegamenti diretti a schede o file che identificano chiaramente uno dei documenti target, fino alla profondità `max_document_link_depth` (5 livelli per impostazione predefinita).
   - Non attraversare menu o sezioni generiche, inclusi l'albero di **Amministrazione Trasparente** e le sottosezioni di bandi e appalti. La rotta specifica `Disposizioni-generali/Atti-generali` resta controllata come percorso noto.
4. **Ricerca interna del portale e pubblicazione in Trasparenza:**
   - Interrogare per primi i form di ricerca interni individuati nella homepage con le query configurate in `internal_search_queries`, sia per lo statuto sia per il regolamento su referendum/partecipazione. Se manca almeno uno dei documenti, usare le rotte note per completare la ricerca.
   - Verificare sempre separatamente la pubblicazione di entrambi i tipi di documento nella sottosezione **Atti generali**: la ricerca interna dimostra la reperibilità sul sito, ma non sostituisce la verifica della collocazione prescritta. Navigare la sezione anche quando la ricerca ha trovato entrambi i documenti e confrontare i collegamenti trovati lì con i candidati, usando l'URL del file e la scheda/categoria del portale quando disponibile.
   - Se un documento individuato tramite la ricerca interna o in un'altra sezione non risulta collegato anche nella sottosezione **Atti generali**, registrare un'anomalia di reperibilità/pubblicazione specifica per statuto o regolamento, con il collegamento alla scheda. Per le schede J-CityGov verificare anche la categoria riportata nel record, così da riconoscere gli atti classificati esplicitamente come `Atti generali` o `Atti amministrativi generali`.
   - Se la sezione non è configurata, oppure la sua visita fallisce per un errore tecnico, non dichiarare il documento assente dalla sezione: segnalare la verifica non eseguita come problema tecnico. Un HTTP 404/410 sulla rotta configurata costituisce invece una verifica completata senza documenti pubblicati.
   - Nei form POST mantenere i campi di stato e gli eventi del form richiesti dal CMS; supportare anche `multipart/form-data`. Un allegato può essere servito da un endpoint senza estensione (ad esempio `.aspx`): verificarne il contenuto prima di scartarlo come non-documento.
   - Aprire solo i risultati interni al dominio ufficiale o agli host documentali fidati configurati che corrispondono al tipo di documento cercato e limitare il numero di pagine di risultato con `internal_search_max_results`.
   - Se una pagina di navigazione o un risultato di ricerca restituisce un errore HTTP 5xx, registrare l'errore tecnico e proseguire con le altre pagine e query. Conservare i documenti già individuati e non classificare come istituzionalmente mancante il tipo di documento la cui ricerca è stata interrotta da un errore 5xx.
5. **Individuazione dei documenti target:**
   - **Statuto:** cercare la pagina scheda o il link diretto relativo allo *Statuto Comunale* (escludendo avvisi di avvio procedimento, delibere di approvazione, statuti non comunali come quello dei diritti del contribuente o lo Statuto speciale regionale, e statuti di enti distinti come i corpi dei Vigili del Fuoco). Le bozze vanno escluse; un titolo che indica una proposta di modifica non va invece scartato automaticamente se identifica chiaramente lo Statuto comunale: mantenerlo come candidato e segnalare la necessità di verificare la vigenza. Se una pagina di statuto contiene anche allegati non pertinenti, preferire i link che identificano esplicitamente lo statuto. Se sono trovati più candidati, selezionare quello dal titolo più specifico e salvare un solo statuto comunale. Per lo stesso documento disponibile sia come PDF sia come `.p7m`, preferire sempre il PDF e non scaricare il `.p7m` (che serve solo per la verifica della firma, con software locale esterno).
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
    LangCheck --> SearchStatute[Interroga la ricerca interna dalla homepage]
    SearchStatute --> StatuteFound{Statuto e regolamento trovati?}
    StatuteFound -- No --> Nav[Controlla le altre rotte note come fallback]
    StatuteFound -- Sì --> VerifyTransparency[Verifica sempre Atti generali]
    Nav --> VerifyTransparency
    VerifyTransparency --> FindDocs[Cerca scheda/PDF Statuto e Regolamenti referendum]
    FindDocs --> InternalSearch{Manca il regolamento?}
    InternalSearch -- Sì --> SearchSite[Rileva e usa la ricerca interna del portale]
    InternalSearch -- No --> DocsFound{Documenti trovati?}
    SearchSite --> DocsFound

    DocsFound -- No --> HandleErr[Gestione documento mancante / errore]
    DocsFound -- Sì --> ParseMeta[Estrae metadati da pagina scheda HTML]

    ParseMeta --> DryCheck{Opzione -d attiva?}
    DryCheck -- Sì --> PrintDry[Stampa documenti e metadati individuati] --> Loop
    DryCheck -- No --> Download[Scarica il documento originale in data/downloads/slug/]

    Download --> FormatCheck{PDF, PDF/A o altro formato?}
    FormatCheck -- PDF/P7M --> PDFACheck[Verifica PDF/A con veraPDF]
    FormatCheck -- DOC/DOCX --> NonPDFWarning[Registra warning: non è PDF]
    PDFACheck --> LangPDF[Verifica lingua / bilinguismo nel PDF]
    NonPDFWarning --> WriteMeta
    LangPDF --> WriteMeta[Scrive Statuto.meta.json e Regolamento.meta.json]
    WriteMeta --> Loop

    HandleErr --> ContFlag{Opzione -c attiva?}
    ContFlag -- No --> Abort[Mostra errore leggibile ed esce]
    ContFlag -- Sì --> LogErr[Scrive in data/reports/scraper_error.log] --> Loop

    Loop -- Fine lista --> Summary[Genera scraper_summary.json e scraper_report.md] --> End([Fine])
```

## Report Umanamente Leggibile (`data/reports/scraper_report.md`)
Al termine dell'esecuzione (quando non è attivo `-d`), lo scraper genera automaticamente anche un report in formato Markdown (`data/reports/scraper_report.md`) pensato per la lettura umana, contenente:
- **Riepilogo statistico:** comuni analizzati e documenti reperiti; conteggi separati per errori tecnici, errori istituzionali, anomalie di reperibilità e segnalazioni documentali. La mancata reperibilità è descritta senza etichette di gravità, precisando che il mancato rilevamento non prova che il documento non esista.
- **Tabella riepilogativa per comune:** Comunità di Valle, Comune, esito Statuto (`✅`/`❌` con data ultima modifica se disponibile), esito Regolamento Referendum (`✅`/`❌` con titolo), e link cliccabile al PDF locale. Le righe della tabella restano contigue; tutti i dettagli sono riportati nelle sezioni successive per preservare l'anteprima Markdown e la conversione in altri formati.
- **Dettagli raggruppati:** errori tecnici, errori istituzionali, anomalie di reperibilità/pubblicazione e anomalie documentali/formato. I problemi tecnici di verifica PDF/A, come veraPDF assente o non eseguibile, sono raggruppati per causa e non ripetuti per ciascun documento; un esito non verificabile non viene presentato come prova di non conformità.
