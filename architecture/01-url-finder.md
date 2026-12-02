# Modulo 1: Risoluzione e Validazione URL Istituzionali (`src/url_finder`)

## Obiettivo
Verificare la validità strutturale del file dei comuni (`config/comuni.csv`), controllare gli URL istituzionali già presenti e ricercare quelli mancanti, aggiornando il file in modo sicuro e riprendibile.

## Opzioni da riga di comando (CLI)
- `-d`, `--dry-run`: Esegue tutti i controlli e le ricerche, mostra l'esito a schermo, ma non modifica il file CSV né crea file temporanei permanenti.
- `-c`, `--continue-after-error`: Se non trova o non riesce a validare l'URL di un comune, registra l'errore in `data/reports/url_finder_error.log` e prosegue con i comuni successivi invece di interrompere l'esecuzione.

## Struttura del CSV e Gestione Errori Strutturali
- **Colonne obbligatorie:** `codice_istat`, `comune`, `comunita_di_valle`.
  - Se manca una o più colonne standard, il programma si ferma immediatamente indicando quali colonne mancano.
  - Se una riga ha campi obbligatori vuoti o malformati, il programma si ferma indicando il numero di riga e il comune coinvolto.
- **Quarta colonna:** `url_sito_ufficiale`.
  - Se non esiste, viene aggiunta all'intestazione e popolata per tutti i comuni.
  - Se esiste, per ogni riga con URL già presente viene verificata raggiungibilità e pertinenza. Se non è valido, lo scraper prova i domini candidati e la ricerca web per sostituirlo; per le righe con cella vuota avvia direttamente la ricerca.

## Strategia di Ricerca e Normalizzazione Slug
1. **Estrazione del nome canonico:**
   - Per comuni bilingui separati da `-` (es. `Campitello di Fassa-Ciampedel`, `Fierozzo-Vlarötz`, `Ora-Auer`), estrarre la parte in italiano (normalmente la prima) per i domini `.it`/`.tn.it`, mantenendo eventuali alias nelle altre lingue ufficiali (tedesco/ladino) per i domini `.bz.it` (es. `gemeinde.auer.bz.it`) e per la validazione del contenuto.
2. **Normalizzazione (`<slug>`):**
   - Convertire in minuscolo, rimuovere accenti (es. `è` -> `e`, `ò` -> `o`), eliminare completamente spazi, apostrofi e trattini (es. `Sant'Orsola Terme` -> `santorsolaterme`, `Campitello di Fassa` -> `campitellodifassa`).
   - Per un nome che contiene `-`, provare prima lo slug dell'intero nome normalizzato, poi quello della parte prima del primo trattino e una variante che preserva il trattino originale eliminando gli spazi (es. `Pieve di Bono-Prezzo` -> `pievedibono-prezzo`). Ogni variante deve superare la validazione del contenuto; il trattino da solo non determina quale tentativo avrà successo.
   - Per i nomi composti non bilingui che potrebbero coincidere con il nome di un comune soppresso, `url_finder.strict_municipality_names` richiede che il titolo o l'intestazione principale della pagina contenga il nome completo, evitando che un riferimento storico nel testo convalidi il sito di un altro comune.
   - Se non si trova il sito con lo slug completo, provare anche slug progressivamente abbreviati rimuovendo una parola finale alla volta (es. `Pergine Valsugana`: `perginevalsugana`, poi `pergine`). Ogni variante deve superare la validazione del contenuto.
   - Includere inoltre, come varianti successive, lo slug con le parole separate da trattini e, per i nomi senza trattino, lo slug dell'ultimo componente (es. `Castello Tesino`: `castello-tesino`; `Altopiano della Vigolana`: `vigolana`). Anche queste varianti devono superare la validazione del contenuto.
3. **Ordine dei tentativi diretti (prima della ricerca web):**
   - **Eccezione capoluoghi di provincia:** per Trento e Bolzano la forma normale e definitiva è `https://comune.trento.it` e `https://comune.bolzano.it` (senza sigla provinciale).
   - **Dominio provinciale standard Trentino:** `https://www.comune.<slug>.tn.it`, prima con lo slug completo e poi, se necessario, con quello abbreviato prima del trattino.
   - **Dominio provinciale Alto Adige (italiano e tedesco):** `https://www.comune.<slug>.bz.it` e `https://www.gemeinde.<slug_de>.bz.it`.
   - **Varianti storiche in transizione (per gli altri comuni):** `https://www.comune<slug>.it`.
4. **Fallback con ricerca web:**
   - Se nessuno dei domini candidati risponde o supera la validazione, eseguire una ricerca web mirata (es. `"Comune di <nome>" sito ufficiale`) privilegiando risultati su `.tn.it`, `.bz.it` o `.it` istituzionali.

## Validazione dell'URL
Un URL (già presente nel CSV o appena individuato) è considerato valido solo se:
1. Restituisce codice HTTP `200 OK` (seguendo eventuali redirect HTTP/HTTPS e salvando l'URL finale canonico).
2. L'HTML della pagina principale contiene il nome del comune (in italiano o in una delle lingue ufficiali del comune) abbinato a indicatori istituzionali (es. `"Comune di"`, `"Gemeinde"`, `"Amministrazione Trasparente"`, `"Albo Pretorio"`, `"P.IVA"` o `"C.F."`).

## Salvataggio Sicuro e Ripresa (Checkpoint)
- Durante l'elaborazione (se `-d` non è attivo), salvare lo stato di avanzamento in un file temporaneo/parziale (es. `config/comuni.csv.partial`).
- All'avvio, se esiste un file parziale più recente di una soglia configurabile in `config/settings.yaml` (es. `partial_max_age_hours: 24`), il programma riprende l'elaborazione dai comuni non ancora completati; se è più vecchio, lo ignora (o segnala) e riparte da `config/comuni.csv`.
- Al completamento senza errori bloccanti, sovrascrivere `config/comuni.csv` in modo atomico e rimuovere il file `.partial`.
- Salvare eventuali errori (con `-c`) in `data/reports/url_finder_error.log` includendo timestamp, `codice_istat`, `comune`, URL tentati e motivo dettagliato dell'errore.

## Flusso operativo

```mermaid
flowchart TD
    Start([Avvio url_finder]) --> CheckPartial{Esiste .partial recente?}
    CheckPartial -- Sì --> LoadPartial[Carica avanzamento da .partial]
    CheckPartial -- No --> LoadCSV[Legge config/comuni.csv]
    
    LoadPartial --> CheckCols
    LoadCSV --> CheckCols{Esistono le 3 colonne standard?<br/>codice_istat, comune, comunita_di_valle}
    
    CheckCols -- No --> ErrStruct[Segnala errore leggibile ed esce]
    CheckCols -- Sì --> CheckRows{Ogni riga ha i 3 campi valorizzati?}
    CheckRows -- No --> ErrRow[Segnala riga/comune incompleto ed esce]
    CheckRows -- Sì --> CheckCol4{Esiste colonna<br/>url_sito_ufficiale?}
    
    CheckCol4 -- No --> AddCol4[Aggiunge intestazione url_sito_ufficiale]
    CheckCol4 -- Sì --> Loop{Per ogni comune}
    AddCol4 --> Loop

    Loop --> HasURL{Cella URL valorizzata?}
    HasURL -- Sì --> Validate[Verifica HTTP 200 + pertinenza sito comunale]
    HasURL -- No --> TryPatterns[Prova pattern capoluoghi / .tn.it / .bz.it / .it]

    TryPatterns --> PatternOK{Trovato e valido?}
    PatternOK -- Sì --> SetURL[Imposta URL canonico]
    PatternOK -- No --> WebSearch[Fallback ricerca web]

    WebSearch --> SearchOK{Trovato e valido?}
    SearchOK -- Sì --> SetURL
    SearchOK -- No --> HandleErr[Gestione errore]

    Validate --> ValidOK{Valido?}
    ValidOK -- Sì --> SaveStep
    ValidOK -- No --> HandleErr

    HandleErr --> ContFlag{Opzione -c attiva?}
    ContFlag -- No --> Abort[Mostra errore leggibile ed esce]
    ContFlag -- Sì --> LogErr[Scrive in data/reports/url_finder_error.log] --> SaveStep

    SetURL --> SaveStep{Opzione -d attiva?}
    SaveStep -- No --> WritePartial[Aggiorna .partial] --> Loop
    SaveStep -- Sì --> Loop

    Loop -- Fine lista --> FinalDry{Opzione -d attiva?}
    FinalDry -- Sì --> EndDry([Stampa riepilogo senza salvare])
    FinalDry -- No --> AtomicReplace[Sovrascrive comuni.csv e rimuove .partial] --> End([Fine])
```
