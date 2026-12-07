"""SQLite job/audit records with atomic idempotency claims and no automatic retry."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self, runtime: Path):
        self.path = runtime / "state" / "jobs.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                  id TEXT PRIMARY KEY, prepared_id TEXT NOT NULL, idempotency_key TEXT UNIQUE NOT NULL,
                  state TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, operation TEXT NOT NULL,
                  detail TEXT NOT NULL
                );
            """)

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def find_by_key(self, prepared_id: str, idempotency_key: str) -> dict | None:
        with self._connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if row and row["prepared_id"] != prepared_id:
                raise ValueError("Idempotency key is already bound to another prepared run")
            return self._decode(row) if row else None

    def claim_launch(self, prepared_id: str, idempotency_key: str) -> tuple[dict, bool]:
        if not prepared_id or not idempotency_key or len(idempotency_key) > 200:
            raise ValueError("prepared_id and an idempotency key (1..200 characters) are required")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT * FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if old:
                if old["prepared_id"] != prepared_id:
                    raise ValueError("Idempotency key is already bound to another prepared run")
                return self._decode(old), False
            # A different key cannot re-launch the same preparation after an uncertain outcome.
            old = db.execute("SELECT * FROM jobs WHERE prepared_id=?", (prepared_id,)).fetchone()
            if old:
                raise ValueError("This preparation already has a launch record; inspect its job before retrying")
            identity, timestamp = uuid4().hex, now()
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)",
                       (identity, prepared_id, idempotency_key, "launch_requested", "{}", timestamp, timestamp))
            return self._decode(db.execute("SELECT * FROM jobs WHERE id=?", (identity,)).fetchone()), True

    def update(self, job_id: str, state: str, detail: dict) -> dict:
        with self._connection() as db:
            changed = db.execute("UPDATE jobs SET state=?,detail=?,updated_at=? WHERE id=?",
                                 (state, json.dumps(detail, ensure_ascii=False, allow_nan=False), now(), job_id))
            if not changed.rowcount:
                raise KeyError(job_id)
        return self.get(job_id)

    def get(self, job_id: str) -> dict:
        with self._connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            return self._decode(row)

    def list(self, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be in 1..200")
        with self._connection() as db:
            return [self._decode(row) for row in db.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))]

    def audit(self, operation: str, detail: dict) -> None:
        with self._connection() as db:
            db.execute("INSERT INTO audit(at,operation,detail) VALUES (?,?,?)",
                       (now(), operation, json.dumps(detail, ensure_ascii=False, allow_nan=False)))

    @staticmethod
    def _decode(row) -> dict:
        value = dict(row)
        value["detail"] = json.loads(value["detail"])
        value["hardware_verified"] = False
        return value
