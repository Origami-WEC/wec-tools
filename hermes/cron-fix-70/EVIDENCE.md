# #70 — Bus cron: recupero automatico senza riavvio gateway

Pacchetto di patch per il difetto di `cron/scheduler.py` descritto in
Origami-WEC/organization#70, **riallineato alla versione ora deployata (Hermes v0.23.6)** e al
design del PR upstream NousResearch/hermes-agent#164135.

| | |
|---|---|
| Item | Origami-WEC/organization#70 (board: `Blocked`, gate residuo = release upstream) |
| Artefatto | PR bozza **Origami-WEC/wec-tools#1**, branch `issue-70-bus-cron-recupero-automatico-senza-riavvio` |
| Bersaglio misurato | `/opt/hermes` — Hermes `0.23.6`, commit `a6d60eda2aa6d0bf59189a79647ca8e35600a141` (`install-stamp.json`) |
| Ambiente test | Python `3.14.9` (`/opt/hermes/.venv`), `pytest 9.2.0` |
| Misura del | 2026-12-04T16:13Z |

Contenuto della cartella:

- `0001-cron-wedge-recovery.patch` — la fix (solo `cron/scheduler.py`, 110 righe, +59/−14)
- `test_wedge_recovery_v0236.py` — regressione riproducibile (7 test, solo stdlib; gira anche sotto pytest)
- `run-evidence.sh` — esegue i test su albero non patchato (RED) e patchato (GREEN)

---

## 1. Il difetto sulla v0.23.6

`cron/scheduler.py`, `sweep_stale_inflight()` (v0.23.6, ~riga 1063):

```python
elif fut is not None and not fut.done():
    continue  # genuinely still executing
```

Un future **vivo** viene trattato come "sta lavorando". Ma un worker in deadlock (#70) ha
esattamente lo stesso aspetto: `future.done() == False`, nessun progresso, e nessuno lo
interrompe. Risultato: il claim in `_running_job_ids` non viene mai rilasciato (ogni fire
successivo salta con "already running") e la riga in `cron/executions.py` resta
`claimed`/`running` per sempre. Si sblocca solo riavviando il gateway — cioe' esattamente
quello che #70 vieta.

## 2. Cosa fa la patch

Sostituisce quel `continue` con una decisione basata sull'evidenza persistita, riusando il
bound che il codice **gia'** applica ai worker esterni (`_live_owner_stale_after_seconds()`):

- **silenzio oltre il bound** — `max(3 x HERMES_CRON_TIMEOUT, script timeout, 7200s)`, misurato
  da `progress_at` con fallback `claimed_at` — su una riga `claimed`/`running` che appartiene a
  *questo* claim (`claimed_at >= _running_since[key]`): la riga viene chiusa terminale con
  `finish_execution(..., success=False)` (ownership-fenced su process_id/pid, quindi nessun
  processo puo' chiudere la riga di un altro, e una risposta tardiva del thread abbandonato non
  puo' sovrascriverla) e il claim viene rilasciato con `reason="worker-silent"`.
- **fail-closed**, invariato rispetto a upstream: timeout illimitato (bound non derivabile) o
  riga senza `claimed_at` → nessun rilascio; future vivo e recente → `continue` come prima.
- **nessun knob nuovo**: stessa soglia dei worker esterni, nessuna env, nessun campo di config.
- **limite noto e accettato** (come upstream): il thread wedgeato resta vivo nel processo fino
  al riavvio; viene liberato il *claim*, non il thread. Il prossimo tick puo' quindi dispatchare
  una nuova esecuzione mentre la vecchia e' ancora in memoria — e' il comportamento voluto:
  la riga vecchia e' gia' terminale e fenced, quindi i due non si confondono.

Rispetto al pacchetto precedente (v0.21.5):

| | v0.21.5 (superato) | v0.23.6 (questo) |
|---|---|---|
| File toccati | `cron/executions.py` + `cron/scheduler.py` | solo `cron/scheduler.py` |
| Righe patch | 202 | 110 (+59/−14) |
| `progress_at` | da introdurre | gia' presente in `cron/executions.py` |
| `finish_execution` / boundary | da introdurre | gia' presenti e fenced |
| Soglia | nuova costante | `_live_owner_stale_after_seconds()` esistente |
| Allineamento upstream #164135 | no (design autonomo) | hunk verbatim di #164135 |

`cron/executions.py` **non** viene toccato: la v0.23.6 contiene gia' tutto il necessario
(`progress_at`, `finish_execution`, `_live_owner_stale_after_seconds`, `forced_release`,
`get_wedged_job_ids`). Il vecchio file da 202 righe e' quindi obsoleto, non "rotto": la fix
0.23.6 ne e' un sottoinsieme stretto.

## 3. Evidenza misurata

Comando (riproducibile con `./run-evidence.sh`, che usa lo stesso test sui due alberi):

```bash
PYTHONPATH=/opt/data/cache/scratch/w70/tree_base    /opt/hermes/.venv/bin/python test_wedge_recovery_v0236.py
PYTHONPATH=/opt/data/cache/scratch/w70/tree_patched /opt/hermes/.venv/bin/python test_wedge_recovery_v0236.py
```

Risultati reali (albero `base` = copia byte-identica di `/opt/hermes/cron`, sha256
`41d655b2…`; `patched` = stessa copia + patch, sha256 `bcbd2cca…`):

| Albero | Esito | Dettaglio |
|---|---|---|
| v0.23.6 non patchata | **RED** — `4 passed, 3 failed of 7` (`VERDICT RED`) | falliscono i 3 test del difetto: claim non rilasciato, riga ancora `running`, nessun secondo tick idempotente |
| v0.23.6 + patch | **GREEN** — `7 passed, 0 failed of 7` (`VERDICT GREEN`) | — |
| v0.23.6 non patchata, sotto pytest 9.2.0 | **RED** — `3 failed, 4 passed in 2.06s` | stessi 3 test del difetto |
| v0.23.6 + patch, sotto pytest 9.2.0 | **GREEN** — `7 passed in 2.35s` | stessa suite, nessun adattamento |

I 3 test che falliscono solo sulla non patchata (il difetto, non rumore):

| Test | Non patchata | Patchata |
|---|---|---|
| `test_silent_live_future_is_settled_and_released` | FAIL: `sweep_stale_inflight` ritorna `[]` dopo 6h di silenzio | PASS |
| `test_silent_live_future_row_becomes_terminal` | FAIL: riga lasciata `status='running'` | PASS (riga `failed`, `finished_at` valorizzato, errore "silent") |
| `test_release_happens_once` | FAIL: nessun rilascio al primo tick | PASS (secondo tick `[]`) |

I 4 test di non-regressione passano in **entrambi** gli alberi, quindi la patch non li usa come
alibi: misurano solo che non introduce nuovi release.

| Guardia | Condizione | Atteso |
|---|---|---|
| `test_recent_silence_is_still_healthy` | claim vecchio 6h ma `progress_at` 10 min fa | nessun rilascio |
| `test_unlimited_timeout_fails_closed` | bound `None` (timeout illimitato) | nessun rilascio |
| `test_row_without_claimed_at_fails_closed` | riga senza `claimed_at` | nessun rilascio, nessun crash |
| `test_previous_runs_row_does_not_release_a_new_claim` | riga piu' vecchia del claim corrente | nessun rilascio (niente doppio dispatch) |

## 4. Applicabilita' sul deployato

```bash
$ cd /opt/hermes && git apply --check -p1 .../0001-cron-wedge-recovery.patch
# exit 0  (APPLY_CHECK_OK) — nessun conflitto, nessun offset
```

Il patch e' generato contro il file **deployato** (sha256 `41d655b2…`; il risultato patchato
ha sha256 `bcbd2cca…`), non contro un branch upstream: applica pulito sulla 0.23.6 esattamente
come gira ora nei 4 container.

## 5. sha256 degli artefatti

| File | sha256 |
|---|---|
| `/opt/hermes/cron/scheduler.py` (deployato, 0.23.6) | `41d655b2bc9a63776e277cac7a2ee967c64bcac966d6980c2be3498ca67a3817` |
| `cron/scheduler.py` dopo la patch | `bcbd2cca4f59cf802fc8da787027c8dddf89b2eb7b7af6fc90b9a321f279ad13` |
| `/opt/hermes/cron/executions.py` (deployato, non toccato) | `a0a0f3ff0429aeeff395351be77455d348b67e9c4bcff5c4125e29c0feb8e7c8` |
| `0001-cron-wedge-recovery.patch` | `bc6a7e4dd4a44c378e9365f99eba6438d4928bdf3fbd8bdd3df1a126f4ea47f0` |
| `test_wedge_recovery_v0236.py` | `e1737b81e9a028f74940a6f8a780fc621b86c01c67f60232ddec120fe913d1b7` |

Nota sulla riproducibilita': il venv deployato non contiene `pip` ne' `pytest`. I numeri sopra
sono prodotti dal test stdlib (`python3 test_wedge_recovery_v0236.py`) con
`PYTHONPATH=<albero sotto test>`; `pytest 9.2.0` e' stato fornito via `PYTHONPATH` solo per la
riga "sotto pytest", senza installare nulla nell'ambiente.

## 6. Cosa resta

La patch e' un **backport locale** su un deployment pinnato, non una fix di prodotto: il gate
residuo di #70 e' una **release upstream** che contenga #164135. Quando quella release arriva,
questo pacchetto va ritirato (il file deployato conterra' gia' la regola) e #70 si chiude per
upgrade, non per merge di questa PR. Fino ad allora il board resta `Blocked`: non c'e' nulla da
fare lato Origami oltre a tenere il pin e ri-misurare a ogni upgrade.
