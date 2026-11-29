# Istruzioni per GitHub Copilot - Progetto StatutiComunali

1. **Fonte di verità architetturale:** Prima di scrivere o modificare codice in `src/`, consulta sempre `architecture/00-overview.md` e il file specifico del modulo (`01-scraper.md`, `02-catalog-check.md` o `03-ai-analyzer.md`).
2. **Linguaggio e ambiente:** Scrivi codice per Python 3.12+ con type hints espliciti (`typing`) e docstring in italiano.
3. **Configurazione e segreti:** Non inserire mai URL, percorsi file o chiavi API nel codice sorgente. Usa sempre il modulo condiviso `src/common/` per caricare `config/settings.yaml` e `.env`.
4. **Struttura modulare:** Mantieni i tre programmi (`scraper`, `catalog_checker`, `ai_analyzer`) indipendenti ed eseguibili come moduli Python (`python -m src.scraper.main`).
5. **Gestione errori e log:** Usa il modulo standard `logging` invece di `print()` per tracciare l'avanzamento e gli errori sui singoli comuni.
