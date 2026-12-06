# Istruzioni per gli agenti di coding - Progetto StatutiComunali

1. **Documentazione per gli agenti:** Le istruzioni operative per Copilot sono in questo file; le specifiche architetturali sono in `architecture/`. Prima di modificare codice in `src/`, consulta `architecture/00-overview.md` e la specifica del modulo:
   - `src/url_finder/`: `architecture/01-url-finder.md`
   - `src/scraper/`: `architecture/02-scraper.md`
   - `src/catalog_checker/`: `architecture/03-catalog-check.md`
   - `src/ai_analyzer/`: `architecture/04-ai-analyzer.md`
2. **Linguaggio e ambiente:** Scrivi codice per Python 3.12+ con type hints espliciti (`typing`) e docstring in italiano.
3. **Configurazione e segreti:** Non inserire mai URL, percorsi file o chiavi API nel codice sorgente. Usa sempre il modulo condiviso `src/common/` per caricare `config/settings.yaml` e `.env`.
4. **Struttura modulare:** Mantieni `url_finder`, `scraper`, `catalog_checker` e `ai_analyzer` indipendenti ed eseguibili come moduli Python (ad esempio `python -m src.scraper.main`).
5. **Gestione errori e log:** Usa il modulo standard `logging` invece di `print()` per tracciare l'avanzamento e gli errori sui singoli comuni.
