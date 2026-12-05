"""SQLite WAL ledger storage, transactional helpers, and policy loading."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Iterator


DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "configs" / "oe_rewrite_policy.json"


@dataclass(frozen=True)
class LedgerConfig:
    """Configuration for the SQLite WAL ledger connection."""

    db_path: str
    busy_timeout_ms: int = 5000
    synchronous_mode: str = "NORMAL"


def compute_canonical_digest(payload: Any, length: int = 16) -> str:
    """Compute a deterministic SHA-256 hex digest over JSON-serializable payloads."""
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:length]


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Atomically write JSON to disk using a sibling temp file and os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


def load_policy_config(policy_path: str | Path | None = None) -> dict[str, Any]:
    """Load rewrite policy JSON with stable digest metadata."""
    resolved = Path(policy_path) if policy_path else Path(os.environ.get("OE_REWRITER_POLICY", str(DEFAULT_POLICY_PATH)))
    if not resolved.is_file():
        resolved = DEFAULT_POLICY_PATH
    with resolved.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["_policy_digest"] = compute_canonical_digest(data, length=12)
    data["_policy_path"] = str(resolved)
    return data


class OeLedgerDB:
    """SQLite WAL backing store for lexicon epochs, rollout events, and rewrite journals."""

    SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS lexicon_epochs (
        epoch_id TEXT PRIMARY KEY,
        brand_scope TEXT NOT NULL,
        channel TEXT NOT NULL,
        effective_from TEXT NOT NULL,
        effective_to TEXT,
        rollout_percent INTEGER NOT NULL,
        status TEXT NOT NULL,
        epoch_fingerprint TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        paired_epoch_id TEXT,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_lexicon_epochs_scope_status
        ON lexicon_epochs (brand_scope, channel, status);

    CREATE TABLE IF NOT EXISTS epoch_transitions (
        transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
        epoch_id TEXT NOT NULL,
        brand_scope TEXT NOT NULL,
        channel TEXT NOT NULL,
        action TEXT NOT NULL,
        from_status TEXT NOT NULL,
        to_status TEXT NOT NULL,
        previous_fingerprint TEXT NOT NULL DEFAULT '',
        new_fingerprint TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS rewrite_journal (
        receipt_id TEXT PRIMARY KEY,
        query_id TEXT NOT NULL,
        raw_query TEXT NOT NULL,
        normalized_query TEXT NOT NULL,
        brand_scope TEXT NOT NULL,
        channel TEXT NOT NULL,
        epoch_id TEXT NOT NULL,
        epoch_fingerprint TEXT NOT NULL,
        policy_digest TEXT NOT NULL,
        decision_status TEXT NOT NULL,
        canonical_oe_list_json TEXT NOT NULL,
        cache_hit INTEGER NOT NULL DEFAULT 0,
        degraded_empty_hit INTEGER NOT NULL DEFAULT 0,
        store_id TEXT,
        route_bucket INTEGER,
        route_decision TEXT,
        rollout_percent_at_route INTEGER,
        metrics_json TEXT NOT NULL,
        receipt_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE INDEX IF NOT EXISTS idx_rewrite_journal_epoch
        ON rewrite_journal (epoch_id, epoch_fingerprint);

    CREATE INDEX IF NOT EXISTS idx_rewrite_journal_query
        ON rewrite_journal (query_id, created_at);
    """

    # Additive, idempotent column migrations for ledger files created before M8 rollout routing.
    COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
        ("lexicon_epochs", "paired_epoch_id", "TEXT"),
        ("rewrite_journal", "store_id", "TEXT"),
        ("rewrite_journal", "route_bucket", "INTEGER"),
        ("rewrite_journal", "route_decision", "TEXT"),
        ("rewrite_journal", "rollout_percent_at_route", "INTEGER"),
    )

    # Indexes that depend on columns introduced by the additive migrations above.
    POST_MIGRATION_INDEX_SQL = """
    CREATE INDEX IF NOT EXISTS idx_rewrite_journal_normalized
        ON rewrite_journal (normalized_query, epoch_id);

    CREATE INDEX IF NOT EXISTS idx_rewrite_journal_store_route
        ON rewrite_journal (store_id, route_decision);
    """

    def __init__(self, config: LedgerConfig | str | Path) -> None:
        if isinstance(config, (str, Path)):
            self.config = LedgerConfig(db_path=str(config))
        else:
            self.config = config
        self._is_memory = self.config.db_path == ":memory:"
        self._memory_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            Path(self.config.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _open_connection(self) -> sqlite3.Connection:
        if self._is_memory:
            if self._memory_conn is None:
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                self._memory_conn = conn
            return self._memory_conn
        conn = sqlite3.connect(
            self.config.db_path,
            timeout=self.config.busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(f"PRAGMA synchronous = {self.config.synchronous_mode}")
        conn.execute(f"PRAGMA busy_timeout = {self.config.busy_timeout_ms}")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        """Create schema tables, apply additive migrations, and verify WAL mode for file DBs."""
        conn = self._open_connection()
        try:
            conn.executescript(self.SCHEMA_SQL)
            self._apply_column_migrations(conn)
            conn.executescript(self.POST_MIGRATION_INDEX_SQL)
        finally:
            if not self._is_memory:
                conn.close()

    def _apply_column_migrations(self, conn: sqlite3.Connection) -> None:
        """Add columns introduced after the initial snapshot without dropping existing data."""
        for table, column, column_type in self.COLUMN_MIGRATIONS:
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Execute a block inside an explicit SQLite transaction."""
        conn = self._open_connection()
        begin_stmt = "BEGIN IMMEDIATE" if immediate else "BEGIN"
        try:
            if not conn.in_transaction:
                conn.execute(begin_stmt)
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            if not self._is_memory:
                conn.close()

    @contextmanager
    def readonly(self) -> Iterator[sqlite3.Connection]:
        """Provide a read-only connection handle."""
        conn = self._open_connection()
        try:
            yield conn
        finally:
            if not self._is_memory:
                conn.close()

    def journal_mode(self) -> str:
        """Return active SQLite journal_mode pragma."""
        with self.readonly() as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]).lower() if row else "unknown"

    def table_counts(self) -> dict[str, int]:
        """Return row counts for core persisted tables."""
        tables = ("lexicon_epochs", "epoch_transitions", "rewrite_journal")
        counts: dict[str, int] = {}
        with self.readonly() as conn:
            for table in tables:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
                counts[table] = int(row["cnt"]) if row else 0
        return counts

    def close(self) -> None:
        """Close persistent in-memory connection if open."""
        if self._memory_conn is not None:
            self._memory_conn.close()
            self._memory_conn = None
