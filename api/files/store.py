"""Transactional file metadata and per-user datasets in a separate namespace."""

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, cast

from fastapi import HTTPException
from pydantic_settings import BaseSettings, SettingsConfigDict

from api.auth.store import AuthStore

# 每用户保留的题集版本数上限：版本载荷是整份题库快照，不清理会单调膨胀 (#501)。
DATASET_VERSION_MAX_PER_USER = 50


class _FileDatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    AUTH_DATABASE_PATH: Path = Path("data/auth/auth.sqlite3")


class FileStore:
    @classmethod
    def from_environment(cls) -> "FileStore":
        """Resolve the same metadata database in API and worker processes."""
        return cls(AuthStore(_FileDatabaseSettings().AUTH_DATABASE_PATH))

    def __init__(self, auth_store: AuthStore):
        self.auth_store = auth_store
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS api_file_runs (
                    run_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0, result_file_id TEXT
                );
                CREATE TABLE IF NOT EXISTS api_file_objects (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
                    filename TEXT NOT NULL, relative_path TEXT NOT NULL UNIQUE,
                    suffix TEXT NOT NULL, category TEXT NOT NULL,
                    size INTEGER NOT NULL, sha256 TEXT NOT NULL,
                    created_at INTEGER NOT NULL, expires_at INTEGER,
                    run_id TEXT, deleted INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS api_file_objects_owner ON api_file_objects(user_id);
                CREATE INDEX IF NOT EXISTS api_file_objects_run ON api_file_objects(run_id,user_id);
                CREATE TABLE IF NOT EXISTS api_file_datasets (
                    user_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS api_recommendation_sets (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    problem_ids TEXT NOT NULL, created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS api_recommendation_sets_owner
                    ON api_recommendation_sets(user_id, created_at, id);
                CREATE TABLE IF NOT EXISTS api_dataset_versions (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, name TEXT NOT NULL,
                    payload TEXT NOT NULL, problem_count INTEGER NOT NULL, created_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS api_dataset_versions_owner
                    ON api_dataset_versions(user_id, created_at, id);
                CREATE TABLE IF NOT EXISTS api_dataset_version_reports (
                    version_id TEXT PRIMARY KEY, payload TEXT NOT NULL,
                    FOREIGN KEY(version_id) REFERENCES api_dataset_versions(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS api_dataset_confirmations (
                    user_id TEXT NOT NULL, confirmation_key TEXT NOT NULL,
                    version_id TEXT NOT NULL, PRIMARY KEY(user_id, confirmation_key)
                );
                CREATE TABLE IF NOT EXISTS api_file_jobs (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, file_id TEXT NOT NULL,
                    mode TEXT NOT NULL, status TEXT NOT NULL,
                    processed INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, result TEXT
                );
                CREATE INDEX IF NOT EXISTS api_file_jobs_source ON api_file_jobs(file_id,status);
            """)

        # Incrementally extend existing auth/file SQLite databases under one writer lock.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            dataset_columns = {row[1] for row in db.execute("PRAGMA table_info(api_file_datasets)")}
            if "revision" not in dataset_columns:
                db.execute(
                    "ALTER TABLE api_file_datasets ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
                )
            columns = {row[1] for row in db.execute("PRAGMA table_info(api_file_runs)")}
            for name, definition in (
                ("result_revision", "INTEGER NOT NULL DEFAULT 0"),
                ("result_digest", "TEXT"),
                ("deleted_revision", "INTEGER"),
                ("result_content_digest", "TEXT"),
                ("deleted_content_digest", "TEXT"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE api_file_runs ADD COLUMN {name} {definition}")

    def connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return self.auth_store.connection()

    def publication(self, run_id: str, user_id: str) -> dict[str, Any]:
        """Internal registry state; deleted revision survives physical object cleanup."""
        with self.connection() as db:
            self.check_run(db, run_id, user_id)
            return dict(
                db.execute(
                    "SELECT * FROM api_file_runs WHERE run_id=? AND user_id=?", (run_id, user_id)
                ).fetchone()
            )

    def activate_snapshot(
        self,
        run_id: str,
        user_id: str,
        file_id: str,
        revision: int,
        digest: str,
        replace_file_id: str | None = None,
        content_digest: str | None = None,
    ) -> str:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_run(db, run_id, user_id)
            run = db.execute(
                "SELECT * FROM api_file_runs WHERE run_id=? AND user_id=?", (run_id, user_id)
            ).fetchone()
            if run["deleted_revision"] is not None and run["deleted_revision"] >= revision:
                raise HTTPException(409, "Artifact deleted")
            if content_digest is not None and run["deleted_content_digest"] == content_digest:
                raise HTTPException(409, "Artifact deleted")
            if run["result_revision"] > revision:
                raise HTTPException(409, "Artifact revision superseded")
            if run["result_revision"] == revision and run["result_digest"] != digest:
                raise HTTPException(409, "Artifact revision content mismatch")
            old = run["result_file_id"]
            if old and old != replace_file_id and run["result_revision"] == revision:
                current = db.execute(
                    "SELECT * FROM api_file_objects WHERE id=? AND user_id=? AND deleted=0 AND (expires_at IS NULL OR expires_at>?)",
                    (old, user_id, int(time.time())),
                ).fetchone()
                if current is not None:
                    if file_id != old:
                        db.execute(
                            "UPDATE api_file_objects SET deleted=1 WHERE id=? AND user_id=?",
                            (file_id, user_id),
                        )
                    return str(old)
            candidate = db.execute(
                "SELECT * FROM api_file_objects WHERE id=? AND user_id=? AND run_id=? AND deleted=0 AND (expires_at IS NULL OR expires_at>?)",
                (file_id, user_id, run_id, int(time.time())),
            ).fetchone()
            if (
                candidate is None
                or candidate["sha256"] != digest
                or candidate["category"] != "results"
            ):
                raise HTTPException(409, "Invalid artifact candidate")
            db.execute(
                "UPDATE api_file_runs SET result_file_id=?,result_revision=?,result_digest=?,result_content_digest=? WHERE run_id=? AND user_id=?",
                (file_id, revision, digest, content_digest, run_id, user_id),
            )
            db.execute(
                "UPDATE api_file_objects SET expires_at=NULL WHERE id=? AND user_id=?",
                (file_id, user_id),
            )
            if old and old != file_id:
                db.execute(
                    "UPDATE api_file_objects SET deleted=1 WHERE id=? AND user_id=?", (old, user_id)
                )
            return file_id

    def owned_file(self, file_id: str, user_id: str, allow_expired: bool = False) -> dict[str, Any]:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM api_file_objects WHERE id=? AND user_id=? AND deleted=0",
                (file_id, user_id),
            ).fetchone()
            if not row or (
                not allow_expired
                and row["expires_at"] is not None
                and row["expires_at"] <= int(time.time())
            ):
                raise HTTPException(404, "File not found")
            if row["run_id"] is not None:
                self.check_run(db, row["run_id"], user_id)
            return dict(row)

    @staticmethod
    def check_run(db: sqlite3.Connection, run_id: str, user_id: str) -> None:
        row = db.execute(
            "SELECT 1 FROM api_file_runs WHERE run_id=? AND user_id=? AND deleted=0",
            (run_id, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Result not found")

    def register_run(self, run_id: str, user_id: str) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO api_file_runs(run_id,user_id) VALUES (?,?)", (run_id, user_id))

    def activate_result(self, run_id: str, user_id: str, file_id: str) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_run(db, run_id, user_id)
            old = db.execute(
                "SELECT result_file_id FROM api_file_runs WHERE run_id=?", (run_id,)
            ).fetchone()[0]
            db.execute(
                "UPDATE api_file_runs SET result_file_id=? WHERE run_id=? AND user_id=? AND deleted=0",
                (file_id, run_id, user_id),
            )
            if old:
                db.execute(
                    "UPDATE api_file_objects SET deleted=1 WHERE id=? AND user_id=?", (old, user_id)
                )

    def result_file(self, run_id: str, user_id: str) -> dict[str, Any]:
        with self.connection() as db:
            self.check_run(db, run_id, user_id)
            row = db.execute(
                "SELECT result_file_id FROM api_file_runs WHERE run_id=?", (run_id,)
            ).fetchone()
        if not row[0]:
            raise HTTPException(404, "Result not available")
        return self.owned_file(row[0], user_id)

    def add_file(self, record: dict[str, Any], max_user_bytes: int) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if record["run_id"] is not None:
                self.check_run(db, record["run_id"], record["user_id"])
            total = db.execute(
                "SELECT COALESCE(SUM(size),0) FROM api_file_objects WHERE user_id=?",
                (record["user_id"],),
            ).fetchone()[0]
            if total + record["size"] > max_user_bytes:
                raise HTTPException(413, "User file storage limit exceeded")
            db.execute(
                "INSERT INTO api_file_objects(id,user_id,filename,relative_path,suffix,category,size,sha256,created_at,expires_at,run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                tuple(
                    record[k]
                    for k in [
                        "id",
                        "user_id",
                        "filename",
                        "relative_path",
                        "suffix",
                        "category",
                        "size",
                        "sha256",
                        "created_at",
                        "expires_at",
                        "run_id",
                    ]
                ),
            )

    def dataset(self, user_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            row = db.execute(
                "SELECT payload FROM api_file_datasets WHERE user_id=?", (user_id,)
            ).fetchone()
            return cast(list[dict[str, Any]], json.loads(row["payload"])) if row else []

    @staticmethod
    def _dataset_snapshot(db: sqlite3.Connection, user_id: str) -> tuple[str, str]:
        row = db.execute(
            "SELECT payload, revision FROM api_file_datasets WHERE user_id=?", (user_id,)
        ).fetchone()
        payload, revision = (row["payload"], row["revision"]) if row else ("[]", 0)
        token = hashlib.sha256(f"{user_id}:{revision}:{payload}".encode()).hexdigest()
        return token, payload

    def dataset_snapshot(self, user_id: str) -> tuple[str, list[dict[str, Any]]]:
        with self.connection() as db:
            token, payload = self._dataset_snapshot(db, user_id)
        return token, json.loads(payload)

    def save_dataset_version(
        self,
        user_id: str,
        source_token: str,
        name: str,
        problems: list[dict[str, Any]],
        *,
        max_versions: int = DATASET_VERSION_MAX_PER_USER,
        confirmation_key: str | None = None,
        change_report: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        version = {"id": str(uuid.uuid4()), "name": name, "problem_count": len(problems)}
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if confirmation_key is not None:
                previous = self._dataset_confirmation(db, user_id, confirmation_key)
                if previous is not None:
                    return previous
            if self._dataset_snapshot(db, user_id)[0] != source_token:
                raise HTTPException(409, "Governance preview is stale")
            db.execute(
                "INSERT INTO api_dataset_versions VALUES (?,?,?,?,?,?)",
                (version["id"], user_id, name, json.dumps(problems), len(problems), time.time_ns()),
            )
            if change_report is not None:
                db.execute(
                    "INSERT INTO api_dataset_version_reports VALUES (?,?)",
                    (version["id"], json.dumps({**change_report, "version": version})),
                )
            if confirmation_key is not None:
                db.execute(
                    "INSERT INTO api_dataset_confirmations VALUES (?,?,?)",
                    (user_id, confirmation_key, version["id"]),
                )
            # 每用户只保留最近 N 个版本：版本载荷是整份题库快照，不清理会单调膨胀 (#501)。
            db.execute(
                """
                DELETE FROM api_dataset_versions
                WHERE user_id = ? AND id NOT IN (
                    SELECT id FROM api_dataset_versions WHERE user_id = ?
                    ORDER BY created_at DESC, id DESC LIMIT ?
                )
                """,
                (user_id, user_id, max_versions),
            )
        return version

    @staticmethod
    def _dataset_confirmation(
        db: sqlite3.Connection, user_id: str, confirmation_key: str
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT v.id, v.name, v.problem_count FROM api_dataset_confirmations c "
            "LEFT JOIN api_dataset_versions v ON v.id=c.version_id AND v.user_id=c.user_id "
            "WHERE c.user_id=? AND c.confirmation_key=?",
            (user_id, confirmation_key),
        ).fetchone()
        if row is None:
            return None
        if row["id"] is None:
            raise HTTPException(410, "Confirmed dataset version is no longer available")
        return dict(row)

    def dataset_confirmation(self, user_id: str, confirmation_key: str) -> dict[str, Any] | None:
        with self.connection() as db:
            return self._dataset_confirmation(db, user_id, confirmation_key)

    def dataset_versions(self, user_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id, name, problem_count FROM api_dataset_versions WHERE user_id=?"
                    " ORDER BY created_at DESC, id DESC",
                    (user_id,),
                )
            ]

    def dataset_version(self, user_id: str, version_id: str) -> tuple[str, list[dict[str, Any]]]:
        with self.connection() as db:
            row = db.execute(
                "SELECT name, payload FROM api_dataset_versions WHERE user_id=? AND id=?",
                (user_id, version_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Dataset version not found")
        return row["name"], json.loads(row["payload"])

    def dataset_version_report(self, user_id: str, version_id: str) -> dict[str, Any]:
        with self.connection() as db:
            row = db.execute(
                "SELECT r.payload FROM api_dataset_versions v "
                "LEFT JOIN api_dataset_version_reports r ON r.version_id=v.id "
                "WHERE v.user_id=? AND v.id=?",
                (user_id, version_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Dataset version not found")
        if row["payload"] is None:
            raise HTTPException(409, "Historical change report is unavailable for this version")
        return cast(dict[str, Any], json.loads(row["payload"]))

    def save_recommendation_set(self, user_id: str, name: str, problem_ids: list[str]) -> str:
        set_id = str(uuid.uuid4())
        with self.connection() as db:
            db.execute(
                "INSERT INTO api_recommendation_sets VALUES (?, ?, ?, ?, ?)",
                (set_id, user_id, name, json.dumps(problem_ids), int(time.time())),
            )
        return set_id

    def recommendation_sets(self, user_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id, name FROM api_recommendation_sets WHERE user_id=?"
                    " ORDER BY created_at DESC, id DESC",
                    (user_id,),
                )
            ]

    def recommendation_set(self, user_id: str, set_id: str) -> tuple[str, list[str]]:
        with self.connection() as db:
            row = db.execute(
                "SELECT name, problem_ids FROM api_recommendation_sets WHERE user_id=? AND id=?",
                (user_id, set_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Recommendation set not found")
        return row["name"], json.loads(row["problem_ids"])

    def create_job(self, file_id: str, user_id: str, mode: str, max_active: int = 8) -> str:
        job_id, now = str(uuid.uuid4()), int(time.time())
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM api_file_objects WHERE id=? AND user_id=? AND deleted=0 AND (expires_at IS NULL OR expires_at>?)",
                (file_id, user_id, now),
            ).fetchone()
            if not row or row["suffix"] not in {".json", ".csv"} or row["category"] != "upload":
                raise HTTPException(404, "Importable upload not found")
            active = db.execute(
                "SELECT 1 FROM api_file_jobs WHERE file_id=? AND status IN ('pending','running')",
                (file_id,),
            ).fetchone()
            if active:
                raise HTTPException(409, "File is already being imported")
            self._check_import_capacity(db, max_active)
            db.execute(
                "INSERT INTO api_file_jobs(id,user_id,file_id,mode,status,created_at,updated_at) VALUES (?,?,?,?,'pending',?,?)",
                (job_id, user_id, file_id, mode, now, now),
            )
        return job_id

    @staticmethod
    def _check_import_capacity(db: sqlite3.Connection, max_active: int) -> None:
        pending = db.execute(
            "SELECT COUNT(*) FROM api_file_jobs WHERE status IN ('pending','running')"
        ).fetchone()[0]
        if pending >= max_active:
            raise HTTPException(429, "Import capacity reached", headers={"Retry-After": "1"})

    def create_leetcode_job(self, user_id: str, slugs: list[str], max_active: int) -> str:
        return self.create_online_job(user_id, slugs, max_active, "leetcode")

    def create_online_job(self, user_id: str, keys: list[str], max_active: int, kind: str) -> str:
        if kind not in {"leetcode", "codeforces"}:
            raise ValueError("Unsupported online source")
        job_id, now = str(uuid.uuid4()), int(time.time())
        result = {
            "kind": kind,
            "items": [
                {"slug" if kind == "leetcode" else "key": key, "status": "pending"} for key in keys
            ],
            "imported": 0,
            "duplicates": 0,
            "failed": 0,
        }
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_import_capacity(db, max_active)
            # Batch inputs live in the job, so there is no uploaded file to expire.
            db.execute(
                "INSERT INTO api_file_jobs(id,user_id,file_id,mode,status,total,created_at,updated_at,result) VALUES (?,?,?,?,'pending',?,?,?,?)",
                (job_id, user_id, job_id, kind, len(keys), now, now, json.dumps(result)),
            )
        return job_id

    def record_leetcode_item(
        self,
        job_id: str,
        user_id: str,
        index: int,
        outcome: dict[str, Any],
        problem: dict[str, Any] | None,
        max_bytes: int,
        max_items: int,
    ) -> bool:
        return self.record_online_item(
            job_id, user_id, index, outcome, problem, max_bytes, max_items
        )

    def record_online_item(
        self,
        job_id: str,
        user_id: str,
        index: int,
        outcome: dict[str, Any],
        problem: dict[str, Any] | None,
        max_bytes: int,
        max_items: int,
    ) -> bool:
        """Commit the item result and any personal library write together."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT processed,total,result FROM api_file_jobs WHERE id=? AND user_id=? AND mode IN ('leetcode','codeforces') AND status='running'",
                (job_id, user_id),
            ).fetchone()
            if job is None or job["processed"] != index:
                return False
            result = json.loads(job["result"])
            item = result["items"][index]
            if problem is not None:
                try:
                    imported, _ = self._merge_dataset(
                        db, user_id, [problem], "append", max_bytes, max_items
                    )
                except HTTPException as error:
                    if error.status_code != 413:
                        raise
                    outcome = {"status": "failed", "error": "library_limit", "retryable": False}
                else:
                    outcome = {
                        "status": "imported" if imported else "duplicate",
                        "problem_id": problem["problem_id"],
                    }
            item.update(outcome)
            counter = {"imported": "imported", "duplicate": "duplicates", "failed": "failed"}
            result[counter[item["status"]]] += 1
            processed = index + 1
            status = "completed" if processed == job["total"] else "running"
            db.execute(
                "UPDATE api_file_jobs SET status=?,processed=?,result=?,updated_at=? WHERE id=? AND user_id=?",
                (status, processed, json.dumps(result), int(time.time()), job_id, user_id),
            )
            return True

    def job(self, job_id: str, user_id: str) -> dict[str, Any]:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM api_file_jobs WHERE id=? AND user_id=?", (job_id, user_id)
            ).fetchone()
            if not row:
                raise HTTPException(404, "Import job not found")
            result = dict(row)
            result["result"] = json.loads(result["result"]) if result["result"] else None
            return result

    def claim_job(self, job_id: str, user_id: str) -> bool:
        with self.connection() as db:
            return (
                db.execute(
                    "UPDATE api_file_jobs SET status='running',updated_at=? WHERE id=? AND user_id=? AND status='pending'",
                    (int(time.time()), job_id, user_id),
                ).rowcount
                == 1
            )

    def progress(self, job_id: str, processed: int, total: int) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE api_file_jobs SET processed=?,total=?,updated_at=? WHERE id=? AND status IN ('running','paused')",
                (processed, total, int(time.time()), job_id),
            )

    def pause_job(self, job_id: str) -> None:
        with self.connection() as db:
            db.execute(
                "UPDATE api_file_jobs SET status='paused',updated_at=? WHERE id=? AND status='running'",
                (int(time.time()), job_id),
            )

    def sync_task_status(
        self, job_id: str, user_id: str, status: str, expected_status: str | None = None
    ) -> str | None:
        """Mirror lifecycle without replacing validation checkpoints or results."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE api_file_jobs SET status=?,updated_at=? WHERE id=? AND user_id=? AND status NOT IN ('completed','failed','cancelled') AND (? IS NULL OR status=?)",
                (status, int(time.time()), job_id, user_id, expected_status, expected_status),
            )
            row = db.execute(
                "SELECT status FROM api_file_jobs WHERE id=? AND user_id=?", (job_id, user_id)
            ).fetchone()
            return row["status"] if row is not None else None

    def restore_task_status(self, job_id: str, user_id: str, expected: str, previous: str) -> None:
        """Compensate a failed business commit without touching a newer transition."""
        with self.connection() as db:
            db.execute(
                "UPDATE api_file_jobs SET status=?,updated_at=? WHERE id=? AND user_id=? AND status=?",
                (previous, int(time.time()), job_id, user_id, expected),
            )

    def fail_job(self, job_id: str, details: dict[str, Any]) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = db.execute(
                "SELECT result FROM api_file_jobs WHERE id=? AND mode IN ('leetcode','codeforces')",
                (job_id,),
            ).fetchone()
            if batch is not None:
                details = {**json.loads(batch["result"]), **details}
            db.execute(
                "UPDATE api_file_jobs SET status='failed',result=?,updated_at=? WHERE id=? AND status IN ('pending','running')",
                (
                    json.dumps(details, ensure_ascii=False, allow_nan=False),
                    int(time.time()),
                    job_id,
                ),
            )

    @staticmethod
    def expire_imports(db: sqlite3.Connection, now: int, timeout: int) -> None:
        """Close stalled imports under the cleanup transaction."""
        rows = db.execute(
            "SELECT id,mode,result FROM api_file_jobs WHERE status IN ('pending','running') AND updated_at<=?",
            (now - timeout,),
        ).fetchall()
        details = {"status_code": 409, "detail": "Import interrupted or timed out"}
        for row in rows:
            result: dict[str, Any] = details
            if row["mode"] in {"leetcode", "codeforces"}:
                result = {**json.loads(row["result"]), **details}
                for item in result["items"]:
                    if item["status"] == "pending":
                        item.update(status="failed", error="timeout", retryable=True)
                        result["failed"] += 1
            db.execute(
                "UPDATE api_file_jobs SET status='failed',result=?,updated_at=? WHERE id=?",
                (json.dumps(result), now, row["id"]),
            )

    def merge_dataset(
        self,
        job_id: str,
        user_id: str,
        problems: list[dict[str, Any]],
        report: dict[str, Any],
        max_bytes: int,
        max_items: int,
    ) -> dict[str, Any]:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM api_file_jobs WHERE id=? AND user_id=? AND status='running'",
                (job_id, user_id),
            ).fetchone()
            if not job:
                raise HTTPException(409, "Import job is no longer active")
            imported, dataset_total = self._merge_dataset(
                db, user_id, problems, job["mode"], max_bytes, max_items
            )
            result = {
                **report,
                "duplicates": len(problems) - imported,
                "imported": imported,
                "dataset_total": dataset_total,
            }
            now = int(time.time())
            db.execute(
                "UPDATE api_file_jobs SET status='completed',processed=total,result=?,updated_at=? WHERE id=? AND user_id=?",
                (json.dumps(result, ensure_ascii=False, allow_nan=False), now, job_id, user_id),
            )
            return result

    def append_problem(
        self, user_id: str, problem: dict[str, Any], max_bytes: int, max_items: int
    ) -> bool:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            imported, _ = self._merge_dataset(
                db, user_id, [problem], "append", max_bytes, max_items
            )
            return bool(imported)

    @staticmethod
    def _merge_dataset(
        db: sqlite3.Connection,
        user_id: str,
        problems: list[dict[str, Any]],
        mode: str,
        max_bytes: int,
        max_items: int,
    ) -> tuple[int, int]:
        old = db.execute(
            "SELECT payload FROM api_file_datasets WHERE user_id=?", (user_id,)
        ).fetchone()
        dataset = json.loads(old["payload"]) if old and mode == "append" else []
        by_id = {p["problem_id"]: p for p in dataset}
        imported = 0
        for problem in problems:
            if problem["problem_id"] not in by_id:
                by_id[problem["problem_id"]] = problem
                imported += 1
        if not imported and mode == "append":
            return 0, len(by_id)
        payload = json.dumps(list(by_id.values()), ensure_ascii=False, allow_nan=False)
        if len(payload.encode("utf-8")) > max_bytes or len(by_id) > max_items:
            raise HTTPException(413, "Merged dataset exceeds limit")
        db.execute(
            "INSERT INTO api_file_datasets(user_id,payload,updated_at,revision) VALUES (?,?,?,1)"
            " ON CONFLICT(user_id) DO UPDATE SET payload=excluded.payload,"
            " updated_at=excluded.updated_at, revision=api_file_datasets.revision+1",
            (user_id, payload, int(time.time())),
        )
        return imported, len(by_id)

    def mark_file_deleted(self, file_id: str, user_id: str) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM api_file_jobs WHERE file_id=? AND status IN ('pending','running')",
                (file_id,),
            ).fetchone():
                raise HTTPException(409, "File is being imported")
            db.execute(
                "UPDATE api_file_objects SET deleted=1 WHERE id=? AND user_id=?", (file_id, user_id)
            )
            db.execute(
                "UPDATE api_file_runs SET deleted_revision=result_revision,deleted_content_digest=result_content_digest WHERE result_file_id=? AND user_id=? AND (deleted_revision IS NULL OR deleted_revision<result_revision)",
                (file_id, user_id),
            )

    def mark_run_deleted(self, run_id: str, user_id: str) -> None:
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_run(db, run_id, user_id)
            db.execute(
                "UPDATE api_file_runs SET deleted=1 WHERE run_id=? AND user_id=?", (run_id, user_id)
            )
            db.execute(
                "UPDATE api_file_objects SET deleted=1 WHERE run_id=? AND user_id=?",
                (run_id, user_id),
            )
