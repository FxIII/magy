# magy

Tool Python + Textual per tracciare, scremare programmaticamente e riprendere le conversazioni di `agy`, con gestione di **workspace** e apertura multi-tab su **iTerm2**.

## Avvio rapido

```bash
magy
# oppure dal repo:
uv run magy
```

## Comandi da tastiera nella TUI

### Navigazione generale
- `Tab` — passa tra vista **Sessioni** e vista **Workspace**
- `u` — annulla l'ultima operazione (Undo multi-step)
- `r` — ricarica i dati da `conversation_summaries.db`
- `q` — esci

### Vista Sessioni
- `Enter` — apre subito la sessione nel terminale corrente (`agy --resume <ID>` nella sua cartella)
- `kk` — conserva (`Keep`) nel workspace **Default**
- `k0`–`k9` — conserva direttamente nel workspace `0`–`9`
- `k` + `Spazio` — apre il selettore dei workspace con le frecce
- `i` — ignora (nasconde dalle suggerite)
- `d` — segna come completata (`Done`)
- `Shift+U` — rimuove lo stato salvato
- `e` — rinomina il titolo della sessione (vuoto ripristina l'originale)
- `n` — aggiunge/modifica una nota rapida
- `/` — ricerca live (titolo, cartella, note e full-text FTS5)
- `a` — alterna tra *Tutte* (default) e solo *Attive + Suggerite*

### Vista Workspace
- `Enter` — apre il workspace in **iTerm2** (una finestra, una tab per ogni sessione conservata)
- `Shift+O` — forza l'apertura in iTerm2 anche delle sessioni già `RUNNING`
- `c` — crea un nuovo workspace
- `e` — rinomina il workspace selezionato
- `x` — elimina il workspace selezionato (spostando le sessioni in `Default`)

## Sottocomandi CLI

```bash
magy open <nome|id|indice>   # apre un workspace in iTerm2
magy stats                   # mostra le statistiche di scoring sul pregresso
```
