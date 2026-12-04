# Issue #70 — C3 evidence: cron wedge recovery

> Origine: `Origami-WEC/organization#70` — pacchetto C3 preparato dentro l'org, NON spedito upstream (gate C1 aperto).

Pacchetto C3 (direzione B, decisione di Mio — commento c:7408312740). Non spedito: in attesa del gate C1.
La issue resta `Blocked`.

## Cosa contiene la fix

`sweep_stale_inflight` non rilasciava mai la chiave in `_running_job_ids` quando il future era ancora
"vivo" ma il worker era bloccato: ogni fire successivo veniva saltato con "already running" fino al
riavvio del gateway. `recover_interrupted_executions` ignorava del tutto le righe
`claimed`/`running` con `process_id == _PROCESS_ID`, lasciandole `running` per sempre.

Due modifiche minime, stesso bound derivato in entrambi i punti:

1. `cron/scheduler.py` — `sweep_stale_inflight` rilascia un claim con future vivo solo quando
   `age >= allowance` **e** il claim ha superato `_live_owner_stale_after_seconds()` senza progresso
   (`_inflight_silence_seconds`). Il progresso viene ora alimentato dal run vivo: il loop del watchdog
   (`_idle_seconds`) chiama `_note_inflight_progress` finché l'agente riporta attività
   (`seconds_since_activity <= 2 * poll`). Senza questo aggancio l'unico stamp era quello scritto alla
   registrazione, quindi un run sano più lungo del bound sarebbe stato rilasciato: buco trovato
   rileggendo la fix e chiuso qui.
2. `cron/executions.py` — `recover_interrupted_executions` considera anche le righe in-process:
   oltre il bound, se `has_live_inflight_claim(job_id)` è falso (lo sweep l'ha appena rilasciato)
   chiude la riga con `_OWNER_WEDGED_REASON`; se il claim è ancora vivo la lascia stare.

Nessuna terminazione del thread bloccato: la sua scrittura terminale viene fenceata dal cambio di
stato. Fail-closed quando il bound non è derivabile (inattività illimitata): un future vivo non viene
mai reclamato.

## Test

`tests/test_wedge_recovery.py`, 6 test: 3 repro (sweep sul future vivo bloccato, chiusura della riga
in-process, refresh del progresso dal run vivo) + 3 guardie (run sano con progresso fresco tenuto,
run dentro l'allowance tenuto, riga in-process con claim vivo non toccata).

Il runner `scripts/run-suite.sh` esegue la suite su due `HERMES_HOME` distinti (profile-a, profile-b);
`--base` copia l'albero vendor non patchato da `/opt/hermes` (prova RED).

## RED — codice non patchato (`./scripts/run-suite.sh --base`)

```
== mode=base profile=profile-a HERMES_HOME=/opt/data/cache/scratch/tmp.G9bQt7ZNHT/profile-a
FAILED tests/test_wedge_recovery.py::test_wedged_live_future_is_released_by_sweep
FAILED tests/test_wedge_recovery.py::test_wedged_in_process_row_is_closed_by_recovery
FAILED tests/test_wedge_recovery.py::test_working_run_with_fresh_progress_is_kept
FAILED tests/test_wedge_recovery.py::test_working_run_inside_allowance_is_kept
FAILED tests/test_wedge_recovery.py::test_live_agent_activity_refreshes_claim_progress
5 failed, 1 passed in 1.86s
-- exit=1
== mode=base profile=profile-b HERMES_HOME=/opt/data/cache/scratch/tmp.G9bQt7ZNHT/profile-b
FAILED tests/test_wedge_recovery.py::test_wedged_live_future_is_released_by_sweep
FAILED tests/test_wedge_recovery.py::test_wedged_in_process_row_is_closed_by_recovery
FAILED tests/test_wedge_recovery.py::test_working_run_with_fresh_progress_is_kept
FAILED tests/test_wedge_recovery.py::test_working_run_inside_allowance_is_kept
FAILED tests/test_wedge_recovery.py::test_live_agent_activity_refreshes_claim_progress
5 failed, 1 passed in 1.89s
-- exit=1
```

Exit aggregato del runner: `1` (RED atteso).

## GREEN — albero patchato (`./scripts/run-suite.sh`)

```
== mode=patched profile=profile-a HERMES_HOME=/opt/data/cache/scratch/tmp.Ii7Qm5NR8l/profile-a
......                                                                   [100%]
6 passed in 8.21s
-- exit=0
== mode=patched profile=profile-b HERMES_HOME=/opt/data/cache/scratch/tmp.Ii7Qm5NR8l/profile-b
......                                                                   [100%]
6 passed in 8.19s
-- exit=0
```

Exit aggregato del runner: `0` (GREEN atteso).

## Ambiente e artefatti

- `Python 3.13.5` (`/opt/hermes/.venv/bin/python` e `python3`)
- `patches/issue-70/0001-cron-wedge-recovery.patch` — 202 righe, diff unificato `-p1` da root installazione
- `sha256 cron/scheduler.py  = 9b3c330d83d451d673af5c94e3d55c3de0b413fdcc5812a96b6569e6c60f702d`
- `sha256 cron/executions.py = b3382105d5c3d9f6d7899f5eb239f14546036c00178a0936f3f623425becac37`
- `sha256 tests/test_wedge_recovery.py = 9311aab23ec90bbb408964e8c84eba8cf31a6d6c15d8f32118d7f017196d2603`
- Verifica applicabilita': `git apply -p1` su copia pulita di `/opt/hermes/cron` → risultato
  `IDENTICAL` ai due file patchati.

## Limiti noti

- Il segnale di progresso usa `agent.get_activity_summary()`; se un agente non lo espone il watchdog
  non stampa progresso e lo sweep resta fail-closed (nessun rilascio prematuro, ma il caso wedge non
  viene recuperato per quel job). Preferibile al rilascio di un run sano.
- Il test di wiring dura ~6,5 s per profilo (attraversa un poll del watchdog da 5 s).
