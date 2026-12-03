"""同秒定序、词典/卡池自动补全与 remote_id 优先 + SHA256 指纹兜底双重去重引擎。"""

from __future__ import annotations

from collections.abc import Sequence

from stella_gacha.collectors.base import CollectedPayload, RawPullRecord, SyncPersistResult
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecordCreate,
    ItemType,
    PoolType,
    RecordSource,
    Region,
    compute_record_hash,
)


def _remote_id_sort_key(remote_id: str | None) -> tuple[int, int, str]:
    """为 remote_id 生成稳定的升序排序键（纯数字按数值序，否则按字典序）。"""
    if remote_id is None:
        return (1, 0, "")
    if remote_id.isdigit():
        return (0, int(remote_id), remote_id)
    return (0, 0, remote_id)


def assign_batch_sequences(items: Sequence[RawPullRecord]) -> list[tuple[RawPullRecord, int]]:
    """为同一 (pool_type, pulled_at) 批次赋予稳定且可复现的 seq_in_batch。

    规则：
    1. 若记录已显式提供 `seq_in_batch`（例如 SSGF/CSV 导入）且同组内无冲突，优先保留；
    2. 否则，同组内按 `remote_id` 升序排列（若无 remote_id 则按输入顺序稳定编号 `0..k-1`）。
    """
    groups: dict[tuple[PoolType, str], list[tuple[int, RawPullRecord]]] = {}
    for orig_idx, item in enumerate(items):
        groups.setdefault((item.pool_type, item.pulled_at), []).append((orig_idx, item))

    assigned: list[tuple[int, RawPullRecord, int]] = []
    for entries in groups.values():
        if all(entry[1].seq_in_batch is not None for entry in entries):
            # 保留导入文件或手工指定的明确序号，确保同序号重复条目可被指纹准确拦截
            for orig_idx, rec in entries:
                assert rec.seq_in_batch is not None
                assigned.append((orig_idx, rec, rec.seq_in_batch))
            continue

        has_any_remote = any(rec.remote_id is not None for _, rec in entries)
        if has_any_remote:
            ordered = sorted(
                entries,
                key=lambda pair: (_remote_id_sort_key(pair[1].remote_id), pair[0]),
            )
        else:
            ordered = list(entries)

        for seq, (orig_idx, rec) in enumerate(ordered):
            assigned.append((orig_idx, rec, seq))

    assigned.sort(key=lambda triple: (triple[1].pulled_at, triple[2], triple[0]))
    return [(rec, seq) for _, rec, seq in assigned]


def enrich_raw_record(item: RawPullRecord, config: ConfigBundle) -> RawPullRecord:
    """利用本地词典与卡池时间表自动补全标准名称、物品类型、卡池期数与 UP 标记。"""
    matched_item = config.find_item(item.item_name)
    if matched_item is None and item.item_id:
        matched_item = config.find_item(item.item_id)

    canonical_name = matched_item.name if matched_item is not None else item.item_name
    item_type = item.item_type
    if item_type == ItemType.UNKNOWN:
        if matched_item is not None:
            item_type = matched_item.item_type
        else:
            item_type = config.rules.pools[item.pool_type].item_category

    banner_id = item.banner_id
    if banner_id is None:
        matched_banner = config.match_banner(
            item.pool_type, item.pulled_at, item_name=canonical_name
        )
        if matched_banner is not None:
            banner_id = matched_banner.banner_id

    is_rate_up = item.is_rate_up
    if is_rate_up is None:
        is_rate_up = config.resolve_is_rate_up(
            pool_type=item.pool_type,
            banner_id=banner_id,
            item_name=canonical_name,
            rarity=item.rarity,
        )

    return item.model_copy(
        update={
            "item_name": canonical_name,
            "item_type": item_type,
            "banner_id": banner_id,
            "is_rate_up": is_rate_up,
        }
    )


def prepare_and_dedup_records(
    *,
    items: Sequence[RawPullRecord],
    account_id: int,
    config: ConfigBundle,
    source: RecordSource,
    existing_remote_ids: set[str] | None = None,
    existing_hashes: set[str] | None = None,
) -> tuple[list[GachaRecordCreate], int]:
    """完成词典补全、批次定序、批内去重与历史对比去重，返回 (待入库列表, 跳过条数)。"""
    seen_remote: set[str] = set(existing_remote_ids) if existing_remote_ids else set()
    seen_hash: set[str] = set(existing_hashes) if existing_hashes else set()

    enriched = [enrich_raw_record(item, config) for item in items]
    sequenced = assign_batch_sequences(enriched)

    unique_records: list[GachaRecordCreate] = []
    skipped = 0

    for item, seq in sequenced:
        rec_hash = compute_record_hash(
            account_id=account_id,
            pool_type=item.pool_type,
            pulled_at=item.pulled_at,
            seq_in_batch=seq,
            item_name=item.item_name,
            rarity=item.rarity,
        )

        # 官方 remote_id 优先判定，其次按确定性 SHA256 指纹兜底
        if item.remote_id is not None and item.remote_id in seen_remote:
            skipped += 1
            continue
        if rec_hash in seen_hash:
            skipped += 1
            continue

        if item.remote_id is not None:
            seen_remote.add(item.remote_id)
        seen_hash.add(rec_hash)

        unique_records.append(
            GachaRecordCreate(
                account_id=account_id,
                remote_id=item.remote_id,
                pool_type=item.pool_type,
                banner_id=item.banner_id,
                item_name=item.item_name,
                item_type=item.item_type,
                rarity=item.rarity,
                is_rate_up=item.is_rate_up,
                pulled_at=item.pulled_at,
                seq_in_batch=seq,
                source=source,
                raw_payload=item.raw_payload,
                record_hash=rec_hash,
            )
        )

    return unique_records, skipped


def persist_collected_payload(
    *,
    db: Database,
    config: ConfigBundle,
    payload: CollectedPayload,
    target_account: Account | None = None,
    default_region: Region = Region.CN,
) -> SyncPersistResult:
    """将采集/导入载荷统一归属账号、双重去重并事务持久化到本地 SQLite。"""
    if target_account is not None:
        account = target_account
    else:
        uid = (payload.uid or "").strip() or "default_local"
        nickname = (payload.nickname or "").strip() or f"旅人 {uid[-4:]}"
        region = payload.region or default_region
        account = db.get_or_create_account(
            AccountCreate(uid=uid, nickname=nickname, region=region)
        )

    existing_remote = db.get_existing_remote_ids(account.id)
    existing_hashes = db.get_existing_hashes(account.id)

    to_insert, pre_skipped = prepare_and_dedup_records(
        items=payload.items,
        account_id=account.id,
        config=config,
        source=payload.source,
        existing_remote_ids=existing_remote,
        existing_hashes=existing_hashes,
    )

    batch_res = db.insert_records(to_insert)
    return SyncPersistResult(
        account=account,
        total_fetched=len(payload.items),
        inserted=batch_res.inserted,
        skipped_duplicates=pre_skipped + batch_res.skipped_duplicates,
        early_stopped_pools=list(payload.early_stopped_pools),
        masked_source_hint=payload.masked_source_hint,
    )
