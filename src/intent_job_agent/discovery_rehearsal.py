"""Offline T58 rehearsal. All destructive fault injection stays in disposable copies."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .discovery_lock import collection_lock
from .discovery_repair import _inventory, _pilot_path, _split
from .domain import InvariantError

_CHILD = """
import os,sqlite3,sys
from pathlib import Path
from intent_job_agent.discovery_lock import collection_lock
with collection_lock(Path(sys.argv[1])) as acquired:
    if not acquired:
        sys.exit(23)
    db=sqlite3.connect(sys.argv[1])
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM discovery_sources")
    os._exit(24)
"""


def _interrupt(path, expected):
    process = subprocess.run([sys.executable, "-c", _CHILD, str(path)], timeout=40, check=False)
    if process.returncode != expected:
        raise InvariantError("Unexpected rehearsal writer result")


def _copy(source, target):
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        return _inventory(dst)


def rehearse(settings):
    live = _pilot_path(settings)
    with TemporaryDirectory(dir=live.parent, prefix="rehearsal-") as folder:
        base = Path(folder)
        active = base / "active.sqlite"
        previous = base / "previous.sqlite"
        candidate = base / "candidate.sqlite"
        with collection_lock(live) as acquired:
            if not acquired:
                raise InvariantError("Pilot is busy")
            before = _copy(live, active)
        with collection_lock(active) as acquired:
            if not acquired:
                raise InvariantError("Unexpected rehearsal writer")
            _interrupt(active, 23)
        _interrupt(active, 24)
        with collection_lock(active) as acquired:
            if not acquired or _copy(active, previous) != before:
                raise InvariantError("Interrupted snapshot did not recover")
            _copy(active, candidate)
            with closing(sqlite3.connect(candidate)) as db:
                restored = _split(db)
                after = _inventory(db)
            os.replace(candidate, active)
            with closing(sqlite3.connect(active)) as db:
                if _inventory(db) != after:
                    raise InvariantError("Candidate changed during upgrade")
                db.execute("CREATE TABLE rehearsal_write AS SELECT 1 AS marker")
                db.commit()
            retained = base / "retained.sqlite"
            _copy(active, retained)
            os.replace(previous, active)
            with closing(sqlite3.connect(active)) as db, closing(sqlite3.connect(retained)) as newer:
                if _inventory(db) != before or newer.execute("SELECT marker FROM rehearsal_write").fetchone() != (1,):
                    raise InvariantError("Rollback lost the original or post-upgrade data")
        return dict(
            installed=False,
            restored=restored,
            writer_recovered=True,
            rollback_preserved=True,
            postings=before["postings"],
            isolated=True,
        )
