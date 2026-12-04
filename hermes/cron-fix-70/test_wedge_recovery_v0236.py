"""Regression for Origami-WEC/organization#70, measured on the DEPLOYED Hermes v0.23.6.

Defect: a cron run whose worker stops making progress while the gateway process stays alive
keeps BOTH
  * its in-flight guard entry (``_running_job_ids``) — the future is never ``done()``, so
    ``sweep_stale_inflight`` hit ``elif fut is not None and not fut.done(): continue`` on
    every tick and every later fire was refused with "already running"; and
  * its ``executions`` row in ``claimed``/``running`` for ever.
Only a gateway restart cleared either, which is exactly what #70 rules out.

Rule under test (identical to upstream PR NousResearch/hermes-agent#164135): a live future
whose OWN ledger row has been silent past ``_live_owner_stale_after_seconds()`` — i.e.
``max(3 x HERMES_CRON_TIMEOUT, script timeout, 7200s)``, silence measured from ``progress_at``
with ``claimed_at`` as fallback — is settled terminal through ``finish_execution``
(ownership-fenced) and its claim released. Unlimited timeout (no derivable bound) or a row
without ``claimed_at``: fail closed, never release. No new knob.

Runs with the stdlib only (the deployed venv ships no pytest) and under pytest too:

    python3 test_wedge_recovery_v0236.py          # this file next to the tree under test
    PYTHONPATH=<tree> python3 test_wedge_recovery_v0236.py

VERDICT line: "RED" expected on an unpatched v0.23.6 tree, "GREEN" on the patched one.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from cron import scheduler as sched

JOB_ID = "job-wedge-70"
# Bound derived by the deployed code with HERMES_CRON_TIMEOUT=600: max(3*600, 0, 7200) = 7200s.
BOUND_S = 7200.0


def _job(job_id: str = JOB_ID, minutes: int = 60) -> dict:
    return {
        "id": job_id,
        "name": "wedge",
        "enabled": True,
        "schedule": {"kind": "every", "minutes": minutes},
    }


def _clear_guard() -> None:
    sched._running_job_ids.clear()
    sched._running_since.clear()
    sched._running_allowance_s.clear()
    sched._running_futures.clear()


@contextmanager
def _rig():
    """Isolated profile home (fresh executions DB) + clean in-process guard."""
    import cron.executions as ex

    home = tempfile.mkdtemp(prefix="w70-prof-")
    saved = {k: os.environ.get(k) for k in ("HERMES_HOME", "HERMES_CRON_TIMEOUT")}
    os.environ["HERMES_HOME"] = home
    os.environ["HERMES_CRON_TIMEOUT"] = "600"
    saved_file = ex.EXECUTIONS_FILE
    ex.EXECUTIONS_FILE = Path(home) / "cron" / "executions.db"
    _clear_guard()
    try:
        yield home
    finally:
        _clear_guard()
        ex.EXECUTIONS_FILE = saved_file
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(home, ignore_errors=True)


def _seed(home, job_id, *, silence_s, claim_age_s=None, bound=BOUND_S, claimed_at_empty=False):
    """A live (never-completing) future plus the ledger row the gateway would have written."""
    import cron.executions as ex

    job = _job(job_id)
    key = sched._inflight_key(job_id, home)
    started = time.time() - (claim_age_s if claim_age_s is not None else silence_s)
    sched._running_job_ids.add(key)
    sched._running_since[key] = started
    sched._running_futures[key] = Future()  # alive, never completes: the wedge
    row = ex.create_execution(job_id, source="cron")
    stamp = (ex._hermes_now() - timedelta(seconds=silence_s)).isoformat()
    with ex._transaction() as conn:
        conn.execute(
            "UPDATE executions SET status='running', claimed_at=?, progress_at=? WHERE id=?",
            ("" if claimed_at_empty else stamp, "" if claimed_at_empty else stamp, row["id"]),
        )
    return job, key, row["id"], bound


def _sweep(home, job, bound):
    import cron.executions as ex

    with patch.object(sched, "_get_hermes_home", return_value=home), \
         patch.object(sched, "mark_job_run"), \
         patch.object(ex, "_live_owner_stale_after_seconds", lambda: bound):
        return sched.sweep_stale_inflight([job])


def _row(execution_id):
    import cron.executions as ex

    with ex._transaction() as conn:
        return dict(conn.execute("SELECT * FROM executions WHERE id=?", (execution_id,)).fetchone())


# ------------------------------------------------------------------ the defect


def test_silent_live_future_is_settled_and_released():
    """Live future + silence past the bound => claim released, not pinned for ever (#70)."""
    with _rig() as home:
        job, key, _, bound = _seed(home, "silent-live", silence_s=6 * 3600)

        released = _sweep(home, job, bound)

        assert released == [job["id"]], (
            "a live future alone must not pin the claim: sweep_stale_inflight returned "
            f"{released!r} for a run silent for 6h (bound {bound:.0f}s)")
        assert key not in sched._running_job_ids


def test_silent_live_future_row_becomes_terminal():
    """The abandoned attempt is settled in the ledger, so history stops saying 'running'."""
    with _rig() as home:
        job, _, execution_id, bound = _seed(home, "silent-live-row", silence_s=6 * 3600)

        _sweep(home, job, bound)

        row = _row(execution_id)
        assert row["status"] == "failed", (
            f"wedged attempt left status={row['status']!r}; the ledger must record it as failed")
        assert row["finished_at"], "settled row carries no finished_at"
        assert "silent" in (row["error"] or ""), f"unexpected error text: {row['error']!r}"


def test_release_happens_once():
    """A settled claim is gone: the next tick reports nothing to release."""
    with _rig() as home:
        job, _, _, bound = _seed(home, "once", silence_s=6 * 3600)

        first = _sweep(home, job, bound)
        assert first == [job["id"]], (
            f"first tick after 6h of silence released {first!r}; the wedged claim must be released once")
        second = _sweep(home, job, bound)
        assert second == [], f"the same claim was released twice: {second!r}"


# --------------------------------------------------------- no-regression guards


def test_recent_silence_is_still_healthy():
    """A run that stamped progress 10 min ago is untouched, however long it has run."""
    with _rig() as home:
        job, key, _, bound = _seed(home, "busy-live", silence_s=600, claim_age_s=6 * 3600)

        assert _sweep(home, job, bound) == []
        assert key in sched._running_job_ids


def test_unlimited_timeout_fails_closed():
    """No derivable bound (timeout illimitato) => a live future is never reclaimed."""
    with _rig() as home:
        job, key, _, bound = _seed(home, "unbounded", silence_s=10 * 3600, bound=None)

        assert _sweep(home, job, bound) == []
        assert key in sched._running_job_ids


def test_row_without_claimed_at_fails_closed():
    """A row with no usable claimed_at cannot be matched to the claim: leave it alone."""
    with _rig() as home:
        job, key, _, bound = _seed(home, "no-stamp", silence_s=6 * 3600, claimed_at_empty=True)

        assert _sweep(home, job, bound) == []
        assert key in sched._running_job_ids


def test_previous_runs_row_does_not_release_a_new_claim():
    """Row older than the in-memory claim = the PREVIOUS run; releasing = double dispatch."""
    with _rig() as home:
        job, key, _, bound = _seed(home, "stale-row", silence_s=7 * 3600, claim_age_s=60)

        assert _sweep(home, job, bound) == []
        assert key in sched._running_job_ids


def _main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = []
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as exc:
            failed.append(name)
            print(f"FAIL {name}: {exc}")
    print(f"\n{len(tests) - len(failed)} passed, {len(failed)} failed of {len(tests)}")
    if failed:
        print("VERDICT RED (defect reproduced / regression present)")
        return 1
    print("VERDICT GREEN")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
