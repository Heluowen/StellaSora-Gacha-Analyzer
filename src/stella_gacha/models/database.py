"""本地 SQLite 持久化层：线程安全 RLock、多账号、双重唯一索引去重、欧非快照与在线备份。"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from stella_gacha.models.schema import (
    TIMESTAMP_FORMAT,
    Account,
    AccountCreate,
    GachaRecord,
    GachaRecordCreate,
    InsertBatchResult,
    ItemType,
    LuckSnapshot,
    LuckSnapshotCreate,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
    compute_record_hash,
    validate_timestamp_str,
)
from stella_gacha.paths import is_unc_or_device_path, restrict_path_to_current_user

CURRENT_SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL,
    nickname    TEXT NOT NULL DEFAULT '旅人账号',
    region      TEXT NOT NULL DEFAULT 'cn',
    created_at  TEXT NOT NULL,
    UNIQUE(uid, region)
);

CREATE TABLE IF NOT EXISTS gacha_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    remote_id     TEXT,
    pool_type     TEXT NOT NULL,
    banner_id     TEXT,
    item_name     TEXT NOT NULL,
    item_type     TEXT NOT NULL,
    rarity        INTEGER NOT NULL CHECK(rarity IN (3, 4, 5)),
    is_rate_up    INTEGER,
    pulled_at     TEXT NOT NULL,
    seq_in_batch  INTEGER NOT NULL DEFAULT 0,
    record_hash   TEXT NOT NULL UNIQUE,
    source        TEXT NOT NULL DEFAULT 'ocr',
    raw_payload   TEXT,
    created_at    TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_records_acct_remote
    ON gacha_records(account_id, remote_id)
    WHERE remote_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_records_acct_pool_time
    ON gacha_records(account_id, pool_type, pulled_at, seq_in_batch);

CREATE TABLE IF NOT EXISTS luck_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    total_pulls     INTEGER NOT NULL,
    composite_score REAL NOT NULL,
    grade           TEXT NOT NULL,
    title           TEXT NOT NULL,
    snapshot_json   TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_acct_time
    ON luck_snapshots(account_id, created_at);

CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def _now_str() -> str:
    return datetime.now().strftime(TIMESTAMP_FORMAT)


def _row_to_account(row: sqlite3.Row) -> Account:
    return Account(
        id=int(row["id"]),
        uid=str(row["uid"]),
        nickname=str(row["nickname"]),
        region=Region(str(row["region"])),
        created_at=str(row["created_at"]),
    )


def _row_to_record(row: sqlite3.Row) -> GachaRecord:
    raw_rate_up = row["is_rate_up"]
    is_rate_up = None if raw_rate_up is None else bool(raw_rate_up)
    raw_source = str(row["source"])
    try:
        source = RecordSource(raw_source)
    except ValueError:
        source = RecordSource.IMPORT
    return GachaRecord(
        id=int(row["id"]),
        account_id=int(row["account_id"]),
        remote_id=None if row["remote_id"] is None else str(row["remote_id"]),
        pool_type=PoolType(str(row["pool_type"])),
        banner_id=None if row["banner_id"] is None else str(row["banner_id"]),
        item_name=str(row["item_name"]),
        item_type=ItemType(str(row["item_type"])),
        rarity=int(row["rarity"]),
        is_rate_up=is_rate_up,
        pulled_at=str(row["pulled_at"]),
        seq_in_batch=int(row["seq_in_batch"]),
        record_hash=str(row["record_hash"]),
        source=source,
        raw_payload=None if row["raw_payload"] is None else str(row["raw_payload"]),
        created_at=str(row["created_at"]),
    )


def _row_to_snapshot(row: sqlite3.Row) -> LuckSnapshot:
    return LuckSnapshot(
        id=int(row["id"]),
        account_id=int(row["account_id"]),
        total_pulls=int(row["total_pulls"]),
        composite_score=float(row["composite_score"]),
        grade=str(row["grade"]),
        title=str(row["title"]),
        snapshot_data=json.loads(str(row["snapshot_json"])),
        created_at=str(row["created_at"]),
    )


class Database:
    """线程安全的本地 SQLite 数据库管理器（所有读写均受 RLock 串行保护）。"""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            if str(db_path) != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL;")
        self.initialize()
        if str(db_path) != ":memory:" and self.db_path.exists():
            restrict_path_to_current_user(self.db_path)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{self.db_path}{suffix}")
                if sidecar.exists():
                    restrict_path_to_current_user(sidecar)

    def __enter__(self) -> Database:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """安全关闭数据库连接。"""
        with self._lock:
            self._conn.close()

    def initialize(self) -> None:
        """初始化表结构与索引并写入 schema 版本号。"""
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA_SQL)
            self._conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION};")

    @property
    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("PRAGMA user_version;").fetchone()
            return int(row[0]) if row is not None else 0

    # -------------------------------------------------------------------------
    # 账号 CRUD
    # -------------------------------------------------------------------------

    def create_account(self, payload: AccountCreate) -> Account:
        """新建账号，若同 (uid, region) 已存在则抛出 sqlite3.IntegrityError。"""
        created_at = _now_str()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO accounts (uid, nickname, region, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (payload.uid, payload.nickname, payload.region.value, created_at),
            )
            account_id = cursor.lastrowid
        assert account_id is not None
        return Account(
            id=int(account_id),
            uid=payload.uid,
            nickname=payload.nickname,
            region=payload.region,
            created_at=created_at,
        )

    def get_account(self, account_id: int) -> Account | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE id = ?",
                (account_id,),
            ).fetchone()
            return _row_to_account(row) if row is not None else None

    def get_account_by_uid(self, uid: str, region: Region = Region.CN) -> Account | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE uid = ? AND region = ?",
                (uid.strip(), region.value),
            ).fetchone()
            return _row_to_account(row) if row is not None else None

    def get_or_create_account(self, payload: AccountCreate) -> Account:
        with self._lock:
            existing = self.get_account_by_uid(payload.uid, payload.region)
            if existing is not None:
                return existing
            return self.create_account(payload)

    def list_accounts(self) -> list[Account]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM accounts ORDER BY id ASC").fetchall()
            return [_row_to_account(row) for row in rows]

    def update_account(
        self,
        account_id: int,
        *,
        nickname: str | None = None,
        region: Region | None = None,
    ) -> Account | None:
        with self._lock:
            existing = self.get_account(account_id)
            if existing is None:
                return None
            new_nickname = nickname.strip() if nickname is not None else existing.nickname
            if not new_nickname:
                raise ValueError("账号昵称不能为空")
            new_region = region if region is not None else existing.region
            with self._conn:
                self._conn.execute(
                    "UPDATE accounts SET nickname = ?, region = ? WHERE id = ?",
                    (new_nickname, new_region.value, account_id),
                )
            return self.get_account(account_id)

    def delete_account(self, account_id: int) -> bool:
        """删除账号并级联清理关联抽卡记录与欧非快照。"""
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return cursor.rowcount > 0

    # -------------------------------------------------------------------------
    # 抽卡记录 CRUD（支持 remote_id + record_hash 双重唯一索引防重）
    # -------------------------------------------------------------------------

    def insert_records(self, records: Sequence[GachaRecordCreate]) -> InsertBatchResult:
        """批量事务入库，自动跳过 remote_id 或 record_hash 冲突的重复记录。"""
        if not records:
            return InsertBatchResult(total=0, inserted=0, skipped_duplicates=0)

        now = _now_str()
        inserted = 0
        with self._lock, self._conn:
            for rec in records:
                assert rec.record_hash is not None
                rate_up_val = None if rec.is_rate_up is None else int(rec.is_rate_up)
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO gacha_records (
                        account_id, remote_id, pool_type, banner_id,
                        item_name, item_type, rarity, is_rate_up,
                        pulled_at, seq_in_batch, record_hash, source,
                        raw_payload, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec.account_id,
                        rec.remote_id,
                        rec.pool_type.value,
                        rec.banner_id,
                        rec.item_name,
                        rec.item_type.value,
                        rec.rarity,
                        rate_up_val,
                        rec.pulled_at,
                        rec.seq_in_batch,
                        rec.record_hash,
                        rec.source.value,
                        rec.raw_payload,
                        now,
                    ),
                )
                if cursor.rowcount > 0:
                    inserted += 1

        total = len(records)
        return InsertBatchResult(
            total=total,
            inserted=inserted,
            skipped_duplicates=total - inserted,
        )

    def get_record(self, record_id: int) -> GachaRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM gacha_records WHERE id = ?",
                (record_id,),
            ).fetchone()
            return _row_to_record(row) if row is not None else None

    def list_records(
        self,
        query: RecordFilter,
        *,
        ascending: bool = True,
    ) -> list[GachaRecord]:
        """按多条件检索记录，默认按抽卡时间正序（便于保底统计）。"""
        clauses = ["account_id = ?"]
        params: list[Any] = [query.account_id]

        if query.pool_type is not None:
            clauses.append("pool_type = ?")
            params.append(query.pool_type.value)
        if query.rarity is not None:
            clauses.append("rarity = ?")
            params.append(query.rarity)
        if query.item_type is not None:
            clauses.append("item_type = ?")
            params.append(query.item_type.value)
        if query.source is not None:
            clauses.append("source = ?")
            params.append(query.source.value)
        if query.keyword:
            escaped_kw = (
                query.keyword.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            clauses.append("item_name LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped_kw}%")

        order_dir = "ASC" if ascending else "DESC"
        sql = (
            f"SELECT * FROM gacha_records WHERE {' AND '.join(clauses)} "
            f"ORDER BY pulled_at {order_dir}, seq_in_batch {order_dir}, id {order_dir}"
        )
        if query.limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([query.limit, query.offset])

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [_row_to_record(row) for row in rows]

    def count_records_filtered(self, query: RecordFilter) -> int:
        """按多条件统计匹配记录总数（用于历史页高效分页）。"""
        clauses = ["account_id = ?"]
        params: list[Any] = [query.account_id]

        if query.pool_type is not None:
            clauses.append("pool_type = ?")
            params.append(query.pool_type.value)
        if query.rarity is not None:
            clauses.append("rarity = ?")
            params.append(query.rarity)
        if query.item_type is not None:
            clauses.append("item_type = ?")
            params.append(query.item_type.value)
        if query.source is not None:
            clauses.append("source = ?")
            params.append(query.source.value)
        if query.keyword:
            escaped_kw = (
                query.keyword.strip()
                .replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            clauses.append("item_name LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped_kw}%")

        sql = f"SELECT COUNT(*) FROM gacha_records WHERE {' AND '.join(clauses)}"
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return int(row[0]) if row is not None else 0

    def count_records(
        self,
        account_id: int,
        *,
        pool_type: PoolType | None = None,
    ) -> int:
        with self._lock:
            if pool_type is None:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM gacha_records WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM gacha_records WHERE account_id = ? AND pool_type = ?",
                    (account_id, pool_type.value),
                ).fetchone()
            return int(row[0]) if row is not None else 0

    def get_existing_remote_ids(
        self,
        account_id: int,
        *,
        pool_type: PoolType | None = None,
    ) -> set[str]:
        """获取指定账号已入库的官方 remote_id 集合，供 HTTP 增量早停判定。"""
        with self._lock:
            if pool_type is None:
                rows = self._conn.execute(
                    "SELECT remote_id FROM gacha_records "
                    "WHERE account_id = ? AND remote_id IS NOT NULL",
                    (account_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT remote_id FROM gacha_records "
                    "WHERE account_id = ? AND pool_type = ? AND remote_id IS NOT NULL",
                    (account_id, pool_type.value),
                ).fetchall()
            return {str(row[0]) for row in rows}

    def get_existing_hashes(
        self,
        account_id: int,
        *,
        pool_type: PoolType | None = None,
    ) -> set[str]:
        """获取指定账号已入库的 record_hash 集合。"""
        with self._lock:
            if pool_type is None:
                rows = self._conn.execute(
                    "SELECT record_hash FROM gacha_records WHERE account_id = ?",
                    (account_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT record_hash FROM gacha_records WHERE account_id = ? AND pool_type = ?",
                    (account_id, pool_type.value),
                ).fetchall()
            return {str(row[0]) for row in rows}

    def update_record(
        self,
        record_id: int,
        *,
        item_name: str | None = None,
        item_type: ItemType | None = None,
        rarity: int | None = None,
        is_rate_up: bool | None = None,
        update_is_rate_up: bool = False,
        banner_id: str | None = None,
        update_banner_id: bool = False,
        pool_type: PoolType | None = None,
        pulled_at: str | None = None,
    ) -> GachaRecord | None:
        """修正单条历史抽卡记录并同步刷新确定性指纹。"""
        with self._lock:
            existing = self.get_record(record_id)
            if existing is None:
                return None

            new_item_name = item_name.strip() if item_name is not None else existing.item_name
            if not new_item_name:
                raise ValueError("item_name 不能为空")
            new_item_type = item_type if item_type is not None else existing.item_type
            new_rarity = rarity if rarity is not None else existing.rarity
            if new_rarity not in (3, 4, 5):
                raise ValueError(f"无效星级: {new_rarity}")
            new_pool_type = pool_type if pool_type is not None else existing.pool_type
            new_is_rate_up = is_rate_up if update_is_rate_up else existing.is_rate_up
            new_banner_id = banner_id if update_banner_id else existing.banner_id
            new_pulled_at = (
                validate_timestamp_str(pulled_at.strip())
                if pulled_at is not None
                else existing.pulled_at
            )

            new_hash = compute_record_hash(
                account_id=existing.account_id,
                pool_type=new_pool_type,
                pulled_at=new_pulled_at,
                seq_in_batch=existing.seq_in_batch,
                item_name=new_item_name,
                rarity=new_rarity,
            )
            rate_up_val = None if new_is_rate_up is None else int(new_is_rate_up)

            try:
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE gacha_records
                        SET pool_type = ?, banner_id = ?, item_name = ?, item_type = ?,
                            rarity = ?, is_rate_up = ?, pulled_at = ?, record_hash = ?
                        WHERE id = ?
                        """,
                        (
                            new_pool_type.value,
                            new_banner_id,
                            new_item_name,
                            new_item_type.value,
                            new_rarity,
                            rate_up_val,
                            new_pulled_at,
                            new_hash,
                            record_id,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise ValueError("更新后的记录与已有抽卡记录完全重复，无法保存修改。") from exc
            return self.get_record(record_id)

    def delete_record(self, record_id: int) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM gacha_records WHERE id = ?", (record_id,))
        return cursor.rowcount > 0

    def delete_records(self, record_ids: Sequence[int]) -> int:
        """在单个 SQLite 事务中批量删除多条抽卡记录（自动分块防参数上限）。"""
        unique_ids = list(dict.fromkeys(int(rid) for rid in record_ids))
        if not unique_ids:
            return 0
        deleted = 0
        chunk_size = 500
        with self._lock, self._conn:
            for start in range(0, len(unique_ids), chunk_size):
                chunk = unique_ids[start : start + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                cursor = self._conn.execute(
                    f"DELETE FROM gacha_records WHERE id IN ({placeholders})",
                    chunk,
                )
                deleted += cursor.rowcount
        return deleted

    def batch_update_records(
        self,
        record_ids: Sequence[int],
        *,
        pool_type: PoolType | None = None,
        item_type: ItemType | None = None,
        rarity: int | None = None,
        is_rate_up: bool | None = None,
        update_is_rate_up: bool = False,
        toggle_is_rate_up: bool = False,
        banner_id_resolver: Callable[[GachaRecord, PoolType, int], str | None] | None = None,
        rate_up_guard: Callable[[PoolType, int], bool] | None = None,
    ) -> tuple[int, int]:
        """在单事务内批量更新多条记录，单条指纹冲突自动回滚该条并统计跳过数。"""
        unique_ids = list(dict.fromkeys(int(rid) for rid in record_ids))
        if not unique_ids:
            return 0, 0
        if rarity is not None and rarity not in (3, 4, 5):
            raise ValueError(f"无效星级: {rarity}")

        updated = 0
        skipped = 0
        only_rate_up_op = (
            pool_type is None
            and item_type is None
            and rarity is None
            and (update_is_rate_up or toggle_is_rate_up)
        )

        with self._lock, self._conn:
            for rid in unique_ids:
                row = self._conn.execute(
                    "SELECT * FROM gacha_records WHERE id = ?",
                    (rid,),
                ).fetchone()
                if row is None:
                    skipped += 1
                    continue
                existing = _row_to_record(row)

                new_pool = pool_type if pool_type is not None else existing.pool_type
                new_type = item_type if item_type is not None else existing.item_type
                new_rarity = rarity if rarity is not None else existing.rarity
                allow_up = rate_up_guard(new_pool, new_rarity) if rate_up_guard else True

                if toggle_is_rate_up:
                    if not allow_up:
                        skipped += 1
                        continue
                    new_up: bool | None = existing.is_rate_up is not True
                elif update_is_rate_up:
                    if is_rate_up is not None and not allow_up:
                        if only_rate_up_op:
                            skipped += 1
                            continue
                        new_up = None
                    else:
                        new_up = is_rate_up
                else:
                    new_up = existing.is_rate_up if allow_up else None

                if banner_id_resolver is not None and pool_type is not None:
                    new_banner = banner_id_resolver(existing, new_pool, new_rarity)
                else:
                    new_banner = existing.banner_id

                new_hash = compute_record_hash(
                    account_id=existing.account_id,
                    pool_type=new_pool,
                    pulled_at=existing.pulled_at,
                    seq_in_batch=existing.seq_in_batch,
                    item_name=existing.item_name,
                    rarity=new_rarity,
                )
                rate_up_val = None if new_up is None else int(new_up)

                self._conn.execute("SAVEPOINT sp_batch_upd")
                try:
                    self._conn.execute(
                        """
                        UPDATE gacha_records
                        SET pool_type = ?, banner_id = ?, item_type = ?,
                            rarity = ?, is_rate_up = ?, record_hash = ?
                        WHERE id = ?
                        """,
                        (
                            new_pool.value,
                            new_banner,
                            new_type.value,
                            new_rarity,
                            rate_up_val,
                            new_hash,
                            rid,
                        ),
                    )
                    self._conn.execute("RELEASE SAVEPOINT sp_batch_upd")
                    updated += 1
                except sqlite3.IntegrityError:
                    self._conn.execute("ROLLBACK TO SAVEPOINT sp_batch_upd")
                    self._conn.execute("RELEASE SAVEPOINT sp_batch_upd")
                    skipped += 1

        return updated, skipped

    def restore_deleted_records(self, records: Sequence[GachaRecord]) -> int:
        """原子撤销删除：按原始快照完整恢复被删除的抽卡记录（保留原 ID 与指纹）。"""
        if not records:
            return 0
        restored = 0
        with self._lock, self._conn:
            for rec in records:
                rate_up_val = None if rec.is_rate_up is None else int(rec.is_rate_up)
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO gacha_records (
                        id, account_id, remote_id, pool_type, banner_id,
                        item_name, item_type, rarity, is_rate_up,
                        pulled_at, seq_in_batch, record_hash, source,
                        raw_payload, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec.id,
                        rec.account_id,
                        rec.remote_id,
                        rec.pool_type.value,
                        rec.banner_id,
                        rec.item_name,
                        rec.item_type.value,
                        rec.rarity,
                        rate_up_val,
                        rec.pulled_at,
                        rec.seq_in_batch,
                        rec.record_hash,
                        rec.source.value,
                        rec.raw_payload,
                        rec.created_at,
                    ),
                )
                if cursor.rowcount > 0:
                    restored += 1
        return restored

    def restore_updated_records(self, records: Sequence[GachaRecord]) -> int:
        """原子撤销修改：将指定记录还原至修改前的完整快照。"""
        if not records:
            return 0
        restored = 0
        with self._lock, self._conn:
            for rec in records:
                rate_up_val = None if rec.is_rate_up is None else int(rec.is_rate_up)
                self._conn.execute("SAVEPOINT sp_undo_upd")
                try:
                    cursor = self._conn.execute(
                        """
                        UPDATE gacha_records
                        SET pool_type = ?, banner_id = ?, item_name = ?, item_type = ?,
                            rarity = ?, is_rate_up = ?, pulled_at = ?, record_hash = ?
                        WHERE id = ?
                        """,
                        (
                            rec.pool_type.value,
                            rec.banner_id,
                            rec.item_name,
                            rec.item_type.value,
                            rec.rarity,
                            rate_up_val,
                            rec.pulled_at,
                            rec.record_hash,
                            rec.id,
                        ),
                    )
                    self._conn.execute("RELEASE SAVEPOINT sp_undo_upd")
                    if cursor.rowcount > 0:
                        restored += 1
                except sqlite3.IntegrityError:
                    self._conn.execute("ROLLBACK TO SAVEPOINT sp_undo_upd")
                    self._conn.execute("RELEASE SAVEPOINT sp_undo_upd")
        return restored

    def list_records_by_time_range(
        self,
        account_id: int,
        pool_type: PoolType,
        *,
        start_at: str,
        end_at: str,
        source: RecordSource | None = None,
    ) -> list[GachaRecord]:
        """按时间闭区间检索指定账号与卡池的抽卡记录（正序，用于分钟级 OCR 归并去重）。"""
        clauses = [
            "account_id = ?",
            "pool_type = ?",
            "pulled_at >= ?",
            "pulled_at <= ?",
        ]
        params: list[Any] = [account_id, pool_type.value, start_at, end_at]
        if source is not None:
            clauses.append("source = ?")
            params.append(source.value)
        sql = (
            f"SELECT * FROM gacha_records WHERE {' AND '.join(clauses)} "
            "ORDER BY pulled_at ASC, seq_in_batch ASC, id ASC"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [_row_to_record(row) for row in rows]

    def replace_ocr_records_atomic(
        self,
        *,
        account_id: int,
        pool_type: PoolType,
        delete_minutes: Sequence[str] = (),
        delete_range: tuple[str, str] | None = None,
        new_records: Sequence[GachaRecordCreate] = (),
    ) -> InsertBatchResult:
        """在单个 SQLite 事务中原子替换指定分钟/区间的旧 OCR 记录并写入归并后的标准序列。"""
        now = _now_str()
        inserted = 0
        with self._lock, self._conn:
            if delete_range is not None:
                self._conn.execute(
                    """
                    DELETE FROM gacha_records
                    WHERE account_id = ? AND pool_type = ? AND source = ?
                      AND pulled_at >= ? AND pulled_at <= ?
                    """,
                    (
                        account_id,
                        pool_type.value,
                        RecordSource.OCR.value,
                        delete_range[0],
                        delete_range[1],
                    ),
                )
            for minute_ts in delete_minutes:
                self._conn.execute(
                    """
                    DELETE FROM gacha_records
                    WHERE account_id = ? AND pool_type = ? AND source = ?
                      AND pulled_at = ?
                    """,
                    (account_id, pool_type.value, RecordSource.OCR.value, minute_ts),
                )
            for rec in new_records:
                assert rec.record_hash is not None
                rate_up_val = None if rec.is_rate_up is None else int(rec.is_rate_up)
                cursor = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO gacha_records (
                        account_id, remote_id, pool_type, banner_id,
                        item_name, item_type, rarity, is_rate_up,
                        pulled_at, seq_in_batch, record_hash, source,
                        raw_payload, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec.account_id,
                        rec.remote_id,
                        rec.pool_type.value,
                        rec.banner_id,
                        rec.item_name,
                        rec.item_type.value,
                        rec.rarity,
                        rate_up_val,
                        rec.pulled_at,
                        rec.seq_in_batch,
                        rec.record_hash,
                        rec.source.value,
                        rec.raw_payload,
                        now,
                    ),
                )
                if cursor.rowcount > 0:
                    inserted += 1

        total = len(new_records)
        return InsertBatchResult(
            total=total,
            inserted=inserted,
            skipped_duplicates=total - inserted,
        )

    # -------------------------------------------------------------------------
    # 欧非快照 CRUD
    # -------------------------------------------------------------------------

    def save_luck_snapshot(self, payload: LuckSnapshotCreate) -> LuckSnapshot:
        created_at = _now_str()
        snapshot_json = json.dumps(payload.snapshot_data, ensure_ascii=False)
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO luck_snapshots (
                    account_id, total_pulls, composite_score, grade, title,
                    snapshot_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.account_id,
                    payload.total_pulls,
                    payload.composite_score,
                    payload.grade,
                    payload.title,
                    snapshot_json,
                    created_at,
                ),
            )
            snapshot_id = cursor.lastrowid
        assert snapshot_id is not None
        return LuckSnapshot(
            id=int(snapshot_id),
            account_id=payload.account_id,
            total_pulls=payload.total_pulls,
            composite_score=payload.composite_score,
            grade=payload.grade,
            title=payload.title,
            snapshot_data=payload.snapshot_data,
            created_at=created_at,
        )

    def list_luck_snapshots(self, account_id: int) -> list[LuckSnapshot]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM luck_snapshots
                WHERE account_id = ?
                ORDER BY created_at ASC, id ASC
                """,
                (account_id,),
            ).fetchall()
            return [_row_to_snapshot(row) for row in rows]

    def get_latest_luck_snapshot(self, account_id: int) -> LuckSnapshot | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM luck_snapshots
                WHERE account_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (account_id,),
            ).fetchone()
            return _row_to_snapshot(row) if row is not None else None

    # -------------------------------------------------------------------------
    # 应用设置 KV 存取与在线备份
    # -------------------------------------------------------------------------

    def set_setting(self, key: str, value: Any) -> None:
        updated_at = _now_str()
        value_json = json.dumps(value, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, value_json, updated_at),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return default
            return json.loads(str(row["value_json"]))

    def delete_setting(self, key: str) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
        return cursor.rowcount > 0

    def list_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM app_settings").fetchall()
            return {str(row["key"]): json.loads(str(row["value_json"])) for row in rows}

    def backup_to(self, destination: Path | str) -> Path:
        """使用 SQLite 官方在线备份 API 将数据库安全备份至指定本地文件（拦截 UNC 与符号链接）。"""
        if is_unc_or_device_path(destination):
            raise ValueError("安全拦截：数据库备份目标禁止使用 UNC 网络路径或设备路径。")
        dest_path = Path(destination)
        if dest_path.is_symlink():
            raise ValueError("安全拦截：数据库备份目标不能是符号链接。")
        if str(self.db_path) != ":memory:" and dest_path.resolve() == self.db_path.resolve():
            raise ValueError("备份目标文件不能与当前正在使用的数据库文件相同。")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if not dest_path.exists():
            dest_path.touch()
        restrict_path_to_current_user(dest_path)
        with self._lock, closing(sqlite3.connect(str(dest_path))) as dest_conn:
            self._conn.backup(dest_conn)
        restrict_path_to_current_user(dest_path)
        return dest_path

    def restore_from(
        self,
        source: Path | str,
        *,
        safety_backup_dir: Path | None = None,
    ) -> Path | None:
        """从本地 SQLite 备份文件安全恢复数据库（完整性与表结构校验 + 自动留存恢复前备份）。"""
        if is_unc_or_device_path(source):
            raise ValueError("安全拦截：数据库恢复来源禁止使用 UNC 网络路径或设备路径。")
        src_path = Path(source)
        if src_path.is_symlink() or not src_path.is_file():
            raise ValueError("数据库备份文件不存在或为非法符号链接。")
        if src_path.stat().st_size > 256 * 1024 * 1024:
            raise ValueError("数据库备份文件超过 256 MB 安全上限。")
        if str(self.db_path) != ":memory:" and src_path.resolve() == self.db_path.resolve():
            raise ValueError("恢复来源不能与当前正在使用的数据库文件相同。")

        ro_uri = f"{src_path.resolve().as_uri()}?mode=ro"
        with self._lock:
            try:
                src_conn = sqlite3.connect(ro_uri, uri=True, timeout=5.0)
            except sqlite3.Error as exc:
                raise ValueError(f"无法打开备份数据库：{exc}") from exc

            try:
                check_row = src_conn.execute("PRAGMA integrity_check").fetchone()
                if check_row is None or str(check_row[0]).lower() != "ok":
                    raise ValueError("备份数据库完整性校验失败，文件可能已损坏。")
                tables = {
                    str(r[0])
                    for r in src_conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
                required = {"accounts", "gacha_records", "app_settings"}
                if not required.issubset(tables):
                    raise ValueError("该文件不是有效的星塔旅人抽卡分析仪数据库备份。")

                safety_path: Path | None = None
                if safety_backup_dir is not None and str(self.db_path) != ":memory:":
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    safety_path = self.backup_to(
                        safety_backup_dir / f"stella_gacha_pre_restore_{stamp}.db"
                    )

                src_conn.backup(self._conn)
                self._conn.execute("PRAGMA foreign_keys = ON;")
                self.initialize()
                return safety_path
            except sqlite3.Error as exc:
                raise ValueError(f"恢复数据库失败：{exc}") from exc
            finally:
                src_conn.close()
