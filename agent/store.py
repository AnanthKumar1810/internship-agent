
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS openings (
    id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
    company TEXT NOT NULL, location TEXT NOT NULL, description TEXT NOT NULL,
    status TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    decision TEXT NOT NULL DEFAULT 'undecided', token TEXT UNIQUE, digest_id TEXT
);
CREATE TABLE IF NOT EXISTS aliases (
    alias TEXT PRIMARY KEY, opening_id TEXT REFERENCES openings(id),
    legacy INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS delivery (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, opening_id TEXT REFERENCES openings(id),
    state TEXT NOT NULL DEFAULT 'pending', error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS resume_jobs (
    opening_id TEXT PRIMARY KEY REFERENCES openings(id),
    state TEXT NOT NULL DEFAULT 'queued', error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def import_legacy(self, path):
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM metadata WHERE key='legacy_import'").fetchone():
                return
            if not Path(path).exists():
                return
            ids = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise ValueError("Legacy history must be a JSON list of source IDs.")
            db.executemany("INSERT OR IGNORE INTO aliases(alias, legacy) VALUES(?, 1)", ((i,) for i in ids))
            db.execute("INSERT INTO metadata VALUES('legacy_import', ?)", (str(len(ids)),))

    def get(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key, value):
        with self.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES(?, ?)", (key, value))

    def opening(self, *, opening_id=None, token=None):
        with self.connect() as db:
            return db.execute("SELECT * FROM openings WHERE id=? OR token=?", (opening_id, token)).fetchone()

    def list_openings(self):
        with self.connect() as db:
            return db.execute("""
                SELECT o.*, j.state AS resume_state, j.error AS resume_error
                FROM openings o LEFT JOIN resume_jobs j ON j.opening_id=o.id
                WHERE o.status != 'legacy' OR o.decision!='undecided'
                ORDER BY o.updated_at DESC, o.id
            """).fetchall()

    def decide(self, opening_id, choice):
        if choice not in {"pursue", "skip"}:
            raise ValueError("Choose Pursue or Skip.")
        with self.connect(write=True) as db:
            opening = db.execute("SELECT decision FROM openings WHERE id=?", (opening_id,)).fetchone()
            if not opening:
                raise ValueError("Opening unavailable.")
            if opening["decision"] == choice:
                return
            if opening["decision"] != "undecided":
                raise ValueError("This opening already has a recorded decision.")
            db.execute("UPDATE openings SET decision=? WHERE id=?", (choice, opening_id))
            if choice == "pursue":
                db.execute("INSERT INTO resume_jobs(opening_id) VALUES(?)", (opening_id,))

    def retry_resume(self, opening_id):
        with self.connect(write=True) as db:
            changed = db.execute("""
                UPDATE resume_jobs SET state='queued', error='' WHERE opening_id=? AND state IN ('failed','review PDF')
            """, (opening_id,)).rowcount
            if not changed:
                raise ValueError("Only a failed draft or a draft with PDF issues can be retried.")

    def recover(self):
        with self.connect(write=True) as db:
            db.execute("UPDATE resume_jobs SET state='queued' WHERE state='running'")
            db.execute("""
                UPDATE delivery SET state='uncertain', error='Interrupted during email handoff'
                WHERE state='sending'
            """)
