# Diagnosi dei 3 guasti di `hermes cron doctor` (reindex, freschezza, calibration)

- **Issue**: Origami-WEC/organization#112 — origine: misura read-only di @Camuy del 2026-12-03 dentro #70
- **Autore**: @Org-Marco (chief-engineer), 2026-12-04
- **Ambiente misurato**: container `origami-hermes-chief-engineer`, home `/opt/data`, utente `hermes`
- **Classe**: C3 — sola diagnosi. Nessuna modifica ai container, nessun restart, nessuna spesa, nessun contenuto verso l'esterno.

## 0. Esito

I tre sintomi **non hanno una causa comune unica**, ma due dei tre discendono dallo stesso fatto esterno:

| # | Sintomo riportato | Causa radice misurata | Natura |
|---|---|---|---|
| A | reindex memoria → **exit=2** (root inesistenti) | `memory-reindex.py` ha come default la lista path **del CEO** (dentro il clone infra); chiunque invochi il `.py` senza `--paths-file` indicizza 14 root che su questa istanza non esistono. Exit 2 è inoltre *hard-fail* su una singola root mancante | difetto di codice + difetto di design |
| A' | (stesso job, guasto corrente) | **credito OpenRouter esaurito**: `total_credits=300`, `total_usage=300.200085813` → saldo −0,20 USD → HTTP 402 sugli embedding | causa esterna (account) |
| B | freschezza → **exit=1** | nessun guasto proprio: è la **cascata** di A' (entrambi i giri di re-index escono 1). Ma lo script **non misura l'età** dell'indice: dichiara `ok` un indice fermo al 2026-11-20 | cascata + difetto di design |
| C | decisioning-calibration → **exit=4** | primario 402 (credito) + **fallback strutturalmente inutilizzabile** (modello chat inviato all'endpoint `decisions` → 400) → 0 item valutati su 34 → gate sanity FAIL | causa esterna + difetto di codice |

Fatto aggiuntivo, fuori dai tre: il job cron **`338a9388c976` (`decisioning-calibration`) non esiste su questa istanza** (§5).

## 1. Metodo

Tutto in sola lettura: esecuzione degli script reali, lettura di `/opt/data/cron/jobs.json`, `/opt/data/cron/executions.db` (via modulo Python `sqlite3`: il CLI non è installato), interrogazione Qdrant in lettura, catalogo modelli e endpoint crediti OpenRouter. Nessuna scrittura su Qdrant, nessuna modifica agli script di produzione.

## 2. Causa esterna comune: credito OpenRouter esaurito

`OPENROUTER_API_KEY` ed `EMBEDDING_API_KEY` sono **la stessa chiave** (stessi contatori) e il conto è in negativo:

```
$ curl -H "Authorization: Bearer $KEY" https://openrouter.ai/api/v1/credits
{"data":{"total_credits":300,"total_usage":300.200085813}}
```

Saldo = **−0,20 USD** → ogni chiamata a pagamento risponde 402. Questo spiega il guasto *corrente* del reindex (exit 1, non 2) e il 402 del modello primario di calibration. È l'unico punto che richiede una decisione di spesa (C2): ricaricare il credito **oppure** passare gli embedding a un modello locale. Non l'ho toccato.

## 3. Sintomo A — reindex: exit=2 «root inesistenti»

### 3.1 Riproduzione con l'entrypoint deployato (percorso sano dei path)

```
$ sh /opt/data/scripts/memory-reindex.sh
staging:          /opt/data/memory-staging
file processati:  1
file rifiutati:   0  (.env e .env*)
redazioni:        8
byte in/out:      113411 -> 113280
chunk stimati:    967
chiavi segrete:   14  escluse (corte/non sensibili): 11
WARNING:hmq_reindex.embeddings:Embedding attempt 1/3 failed: 402 Client Error: Payment Required for url: https://openrouter.ai/api/v1/embeddings. Retrying in 1s...
WARNING:hmq_reindex.embeddings:Embedding attempt 2/3 failed: 402 Client Error: Payment Required for url: https://openrouter.ai/api/v1/embeddings. Retrying in 2s...
ERROR:hmq_reindex.embeddings:Embedding failed after 3 attempts: 402 Client Error: Payment Required for url: https://openrouter.ai/api/v1/embeddings
Traceback (most recent call last):
  File "/opt/data/work/origami-infra/scripts/memory-reindex.py", line 189, in <module>
    sys.exit(main())
  File "/opt/data/work/origami-infra/scripts/memory-reindex.py", line 167, in main
    result = indexer.index(
EXIT=1
```

Con la lista path corretta il guasto è **exit 1** (402), non 2.

### 3.2 Riproduzione dell'exit=2 (difetto del default)

```
$ /opt/hermes/.venv/bin/python3 /opt/data/work/origami-infra/scripts/memory-reindex.py
root inesistenti: /opt/data/work/mio-brain, /opt/data/work/mio-brain-os, /opt/data/skills/business, /opt/data/skills/creative, /opt/data/skills/data, /opt/data/skills/devops, /opt/data/skills/email, /opt/data/skills/github, /opt/data/skills/media, /opt/data/skills/mlops, /opt/data/skills/note-taking, /opt/data/skills/productivity, /opt/data/skills/research, /opt/data/skills/smart-home
EXIT=2
```

14 root, tutte appartenenti al **profilo CEO** (Mio), non al chief-engineer.

### 3.3 Causa radice

- `memory-reindex.py:45` — `DEFAULT_PATHS_FILE = Path(__file__).resolve().parent.parent / "services/hermes/knowledge/memory-paths.txt"`: il default è la lista **del CEO**, versionata dentro il clone infra condiviso da tutte le figure.
- L'entrypoint corretto (`/opt/data/scripts/memory-reindex.sh`) passa invece `/opt/data/memory-paths.txt`, che `sync-agents.sh:162` scrive per figura (`scripts/memory-paths/<figura>.txt` → `<home>/memory-paths.txt`).
- Quindi: **lo script funziona solo se invocato dal wrapper**. Qualunque invocazione diretta del `.py` (diagnostica, doctor, cron di un'altra figura, clone fresco senza file deployato) esegue la lista del CEO e muore con exit 2 su qualunque istanza non-CEO. Riproducibile al 100%.
- Secondo difetto, indipendente: una **singola** root mancante (`memory-reindex.py:152`) porta a `sys.exit(2)` e ferma l'intero re-index. Precedente identico: incident `fb4a11…343`, 2026-10-09 → 2026-10-12 `root inesistenti: /opt/data/skills/paperclip`, risolto aggiungendo il path — non correggendo il meccanismo.

### 3.4 Nota onesta sul dato di @Camuy

Nella finestra conservata da `executions.db` di questa istanza (2026-12-01 → 2026-12-04, 80 esecuzioni del job `fb4a11ab35c1`) **tutte** le run sono fallite con 402 e **nessuna** con exit 2: il reindex deployato non produce exit 2. L'exit=2 misurato il 2026-12-03 proviene quindi da un'invocazione fuori dal wrapper o da un'altra delle 4 istanze — che non ho ispezionato (C3). Il difetto è però riprodotto qui al 100% (§3.2), e la correzione in §6 lo rende impossibile in entrambi i casi.

## 4. Sintomo B — freschezza: exit=1

### 4.1 Evidenza verbatim

```
collection agent_chief_engineer_hybrid_knowledge: 4941 punti, dimensione 2048 — ok
reindex giro 1: exit=1 nuovi/cambiati/cancellati=?
reindex giro 2: exit=1 nuovi/cambiati/cancellati=?
ALARM: il re-index e' uscito != 0 (giro1=1 giro2=1)
EXIT=1
```

### 4.2 Causa radice

- `memory-freshness.sh:79-80`: l'exit 1 è **solo** la propagazione dei due giri di re-index falliti. Non c'è alcun guasto autonomo della freschezza.
- **Difetto 1 — la causa non viene riportata**: le righe 22-23 catturano `run1`/`run2` con `2>&1`, ma poi (righe 25-27) se ne estrae solo il conteggio `nuovi/cambiati/cancellati`; quando il formato non c'è, esce `?` e lo stderr (il 402, la vera causa) viene buttato. Il job di freschezza è quindi cieco proprio quando serve.
- **Difetto 2 — «freschezza» che non misura la freschezza**: le righe 65-70 verificano solo che la collection esista, abbia punti e dimensione 2048. Nessun controllo sull'età. Misura su **tutti** i 4941 punti: `max(created_at) = 2026-11-20T23:15:46Z`, cioè indice **fermo da 14 giorni**, e lo script stampa `ok`. Con questa logica, un indice congelato è «sano» per sempre.

## 5. Sintomo C — decisioning-calibration: exit=4

### 5.1 Evidenza verbatim (una domanda, come la invia il calibratore)

```
$ systemone.handle({"state": ..., "questions": ...})
{"error": "Decisions API call failed",
 "detail": "liquid/d1-ultra-20261015: HTTP 402: {\"error\":{\"message\":\"Insufficient credits...\",\"code\":402,...}} | nvidia/nemotron-3.5-lightning:free: HTTP 400: {\"error\":{\"message\":\"Model nvidia/nemotron-3.5-lightning does not exist\",\"code\":400}}"}
```

E il calibratore completo:

```
$ python3 /opt/data/scripts/decisioning/calibrate.py --no-write
## liquid/d1-ultra-20261015

- items: 34  graded: 0  errors: 34
- accuracy: None   brier: None (0.25 = coin flip)
- avg latency: 122 ms   total cost: $0.0
- GATE SANITY: FAIL (min yes=None must be > 0.7; max no=None must be < 0.45)
...
| noul-01 | - | - | ERROR Decisions API call failed | - | - |
...
EXIT=4
```

(34 valutazioni su 17 item di `labeled_set.json`: nessuna risposta, quindi nessuna metrica.)

### 5.2 Causa radice

1. **Primario 402**: `liquid/d1-ultra-20261015` è un *decisions model* e viene chiamato su `https://openrouter.ai/api/alpha/decisions` (`plugins/systemone/__init__.py:49`); il conto è in negativo (§2). Il modello è valido per quell'endpoint (risponde 402, non 400).
2. **Fallback inutilizzabile per costruzione**: `_fallback()` è un modello **chat** (`nvidia/nemotron-3.5-lightning:free`) ma il loop di fallback (`__init__.py`, righe 233+ — `for model in models: _call(model, payload, key)`) usa **lo stesso** `ENDPOINT` decisions per tutti i modelli. Prova diretta: la stessa chiamata sull'endpoint chat corretto **funziona**:

   ```
   $ curl .../api/v1/chat/completions -d '{"model":"nvidia/nemotron-3.5-lightning:free",...}'
   HTTP=200  {"id":"gen-…","model":"nvidia/nemotron-3.5-lightning:free","provider":"Nvidia",...,"choices":[…]}
   ```

   Il modello esiste ed è usabile: è l'endpoint a essere sbagliato. Risultato: quando il primario fallisce **non esiste seconda via**, e il 400 maschera il 402.
3. **Effetto sul gate**: `calibrate.py:219-220` esce 4 se almeno un record ha `sanity.pass == false`. Con 0 item valutati il gate sanity è FAIL per definizione → exit 4.
4. **Diagnosi resa impossibile**: `calibrate.py:133` salva nel record solo `data["error"]` e **scarta `data["detail"]`** (dove stanno 402 e 400). Per questo il report dice solo «Decisions API call failed» e la causa è invisibile a chi legge il log del cron.

### 5.3 Fatto aggiuntivo: il job non esiste su questa istanza

`LAVORO.md` documenta il job `338a9388c976` (`decisioning-calibration`, 04:40). Su questa istanza:

- `jobs.json` contiene 8 job — `e55a4d3195a6, 86263774a351, 06f8c7c0a890, fb4a11ab35c1, 2271ec4e96d6, 34f1d0b9d5b9, adbe25c8f3ea, 39433de106d9` — e **non** `338a9388c976`;
- `executions` non ha righe per quell'id; non esiste directory di output del calibratore.

Quindi l'exit=4 osservato il 2026-12-03 viene da un'esecuzione **manuale**, non dal cron: il guasto è reale, ma il presidio che dovrebbe accorgersene non è installato qui. Da tracciare separatamente (non è uno dei 3 sintomi, è il motivo per cui nessuno se ne accorgeva).

## 6. Correzioni proposte (non applicate: C3)

| # | File / riga | Modifica | Dove si applica | Classe |
|---|---|---|---|---|
| 1 | `origami-infra/scripts/memory-reindex.py:45,115` | `DEFAULT_PATHS_FILE = Path(os.environ.get("HERMES_HOME", "/opt/data")) / "memory-paths.txt"`; se assente → errore esplicito «passa --paths-file o deploya memory-paths.txt». **Nessun** default implicito alla lista del CEO | repo infra, poi deploy su 4 istanze | C3 (codice) + deploy C2 |
| 2 | `memory-reindex.py:152` | root mancante = **warning e skip** (exit 0 se resta ≥1 root valida); comportamento attuale dietro `--strict` | repo infra | C3 |
| 3 | `memory-reindex.py` (post-embed) | rendere l'errore 402 un messaggio a una riga (`ERRORE: credito embeddings esaurito (HTTP 402)`) invece del traceback: oggi il wrapper non lo mostra e la freschezza lo butta | repo infra | C3 |
| 4 | `memory-freshness.sh:22-27,75-80` | se `rc!=0`, stampare la **prima riga** di stderr di quel giro nella riga `reindex giro N: exit=…` | repo infra | C3 |
| 5 | `memory-freshness.sh:65-70` | aggiungere controllo di età: `max(created_at)` della collection; se più vecchio di `MAX_AGE_H` (proposta 26 h) → `ALARM: indice fermo da N ore` + exit 1 | repo infra | C3 |
| 6 | `scripts/decisioning/calibrate.py:133` | includere `data.get("detail","")[:300]` nel record (e nel render) | repo organization | C3 |
| 7 | `plugins/systemone/__init__.py:49,233+` | fallback per-endpoint: lista di modelli *decisions* validi come fallback, **oppure** instradare i modelli chat su `/api/v1/chat/completions`; non mandare mai un chat-model all'endpoint decisions | plugin systemone | C3 |
| 8 | credito OpenRouter | ricaricare (saldo −0,20 USD) **oppure** passare `EMBEDDING_*` a un modello locale | account / `.env` 4 istanze | **C2 → serve ok di @Camuy** |
| 9 | cron `338a9388c976` | valutare se il job calibration va installato su chief-engineer (oggi assente) o se il presidio è altrove | cron | C2 |

Ordine consigliato: 6 e 4 prima (rendono visibili le cause), poi 1-2-3-5, poi la decisione di spesa 8; 7 richiede una scelta di modello di fallback.

## 7. Limiti di questa diagnosi

- **Non ho ispezionato le altre 3 istanze** (Mio, CSO, HoG): vietato da C3 e non raggiungibili. Se condividono la stessa chiave OpenRouter, il 402 e il calo di freschezza sono comuni a tutte e 4; per confermarlo basta, per istanza: `curl -s -H "Authorization: Bearer $EMBEDDING_API_KEY" https://openrouter.ai/api/v1/credits`.
- L'exit=2 del 2026-12-03 non è nello storico di questa istanza (§3.4): la ricostruzione è per riproduzione, non per replay del log originale.
- Nessuna correzione è stata applicata: nessun file di produzione modificato, nessun restart, nessuna spesa.

## 8. Comandi di riproduzione

```sh
cd /opt/data; export HOME=/opt/data/home; set -a; . /opt/data/.env; set +a

# credito (causa esterna)
curl -s -H "Authorization: Bearer $OPENROUTER_API_KEY" https://openrouter.ai/api/v1/credits

# A) reindex con l'entrypoint corretto -> exit 1 (402)
sh /opt/data/scripts/memory-reindex.sh; echo "EXIT=$?"

# A) reindex col default del clone -> exit 2 (root inesistenti)
/opt/hermes/.venv/bin/python3 /opt/data/work/origami-infra/scripts/memory-reindex.py; echo "EXIT=$?"

# B) freschezza -> exit 1 (cascata, senza causa e senza età)
sh /opt/data/scripts/memory-freshness.sh; echo "EXIT=$?"

# C) calibration -> exit 4 (402 + 400 sul fallback)
python3 /opt/data/scripts/decisioning/calibrate.py --no-write; echo "EXIT=$?"
```
