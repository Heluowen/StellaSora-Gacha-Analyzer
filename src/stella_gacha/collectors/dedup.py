"""同秒定序、词典/卡池自动补全与 remote_id 优先 + SHA256 指纹兜底双重去重引擎。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from stella_gacha.collectors.base import CollectedPayload, RawPullRecord, SyncPersistResult
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecord,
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


def _is_contiguous_subsequence(
    needle: Sequence[tuple[str, int]],
    haystack: Sequence[tuple[str, int]],
) -> bool:
    """判定 needle 是否作为连续子序列完整包含在 haystack 中。"""
    n_len = len(needle)
    h_len = len(haystack)
    if n_len == 0:
        return True
    if n_len > h_len:
        return False
    return any(haystack[i : i + n_len] == needle for i in range(h_len - n_len + 1))


def _count_multiset_overlap(
    left: Sequence[tuple[str, int]],
    right: Sequence[tuple[str, int]],
) -> int:
    """统计两个同分钟记录列表的多重集交集大小（用于准确报告新增与去重跳过条数）。"""
    c_left = Counter(left)
    c_right = Counter(right)
    return sum((c_left & c_right).values())


def _reindex_minute_creates(
    records: Sequence[GachaRecordCreate],
) -> list[GachaRecordCreate]:
    """为同一分钟内的记录按正序重新赋予 0..m-1 的 seq_in_batch 并刷新确定性指纹。"""
    reindexed: list[GachaRecordCreate] = []
    for seq, rec in enumerate(records):
        rec_hash = compute_record_hash(
            account_id=rec.account_id,
            pool_type=rec.pool_type,
            pulled_at=rec.pulled_at,
            seq_in_batch=seq,
            item_name=rec.item_name,
            rarity=rec.rarity,
        )
        reindexed.append(
            rec.model_copy(update={"seq_in_batch": seq, "record_hash": rec_hash})
        )
    return reindexed


def _existing_to_create(rec: GachaRecord) -> GachaRecordCreate:
    return GachaRecordCreate(
        account_id=rec.account_id,
        remote_id=rec.remote_id,
        pool_type=rec.pool_type,
        banner_id=rec.banner_id,
        item_name=rec.item_name,
        item_type=rec.item_type,
        rarity=rec.rarity,
        is_rate_up=rec.is_rate_up,
        pulled_at=rec.pulled_at,
        seq_in_batch=rec.seq_in_batch,
        source=rec.source,
        raw_payload=rec.raw_payload,
        record_hash=rec.record_hash,
    )


def _raw_to_ocr_create(
    item: RawPullRecord,
    *,
    account_id: int,
    seq: int,
) -> GachaRecordCreate:
    return GachaRecordCreate(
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
        source=RecordSource.OCR,
        raw_payload=item.raw_payload,
    )


def _merge_boundary_minute(
    existing: Sequence[GachaRecord],
    incoming: Sequence[GachaRecordCreate],
    *,
    incoming_is_newer: bool,
) -> tuple[list[GachaRecordCreate], int, int, bool]:
    """合并跨越翻页边界的同分钟 OCR 记录，彻底消除单页/分段扫描导致的 seq=0 重复冲突。"""
    if not existing:
        reindexed = _reindex_minute_creates(incoming)
        return reindexed, len(reindexed), 0, True

    ex_sig = [(r.item_name, r.rarity) for r in existing]
    in_sig = [(r.item_name, r.rarity) for r in incoming]

    # 1. 新扫描片段已完整包含于库中该分钟 -> 零重复直接跳过
    if _is_contiguous_subsequence(in_sig, ex_sig):
        return [], 0, len(in_sig), False

    # 2. 新扫描片段完整超集覆盖库中残缺片段 -> 平滑升级替代
    if _is_contiguous_subsequence(ex_sig, in_sig):
        reindexed = _reindex_minute_creates(incoming)
        return reindexed, len(in_sig) - len(ex_sig), len(ex_sig), True

    # 2.5 旧版局部扫描遗留 seq 冲突（同分钟存在重复 seq_in_batch）且新片段完整覆盖旧集合 -> 原地自愈
    has_corrupt_seq = len({r.seq_in_batch for r in existing}) < len(existing)
    if has_corrupt_seq:
        ex_counter = Counter(ex_sig)
        in_counter = Counter(in_sig)
        if all(in_counter[k] >= ex_counter[k] for k in ex_counter):
            reindexed = _reindex_minute_creates(incoming)
            ov = sum((ex_counter & in_counter).values())
            return reindexed, max(0, len(in_sig) - ov), ov, True

    ex_creates = [_existing_to_create(r) for r in existing]
    max_k = min(len(ex_sig), len(in_sig))
    overlap_k = 0
    if incoming_is_newer:
        for k in range(max_k, 0, -1):
            if ex_sig[-k:] == in_sig[:k]:
                overlap_k = k
                break
        merged = list(ex_creates) + list(incoming[overlap_k:])
    else:
        for k in range(max_k, 0, -1):
            if in_sig[-k:] == ex_sig[:k]:
                overlap_k = k
                break
        merged = list(incoming) + list(ex_creates[overlap_k:])

    reindexed = _reindex_minute_creates(merged)
    return reindexed, len(incoming) - overlap_k, overlap_k, True


def _reconcile_ocr_payload_in_db(
    *,
    db: Database,
    account: Account,
    config: ConfigBundle,
    payload: CollectedPayload,
) -> SyncPersistResult:
    """按分钟级窗口与边界重叠策略原子归并 OCR 抽卡记录，彻底消除残缺片段重复与 seq 错位。"""
    enriched = [enrich_raw_record(item, config) for item in payload.items]
    by_pool: dict[PoolType, list[RawPullRecord]] = {}
    for item in enriched:
        by_pool.setdefault(item.pool_type, []).append(item)

    total_inserted = 0
    total_skipped = 0

    for pool_type, pool_items in by_pool.items():
        # 按分钟聚合同时保持输入的精确时间正序
        by_minute: dict[str, list[GachaRecordCreate]] = {}
        for item in pool_items:
            bucket = by_minute.setdefault(item.pulled_at, [])
            bucket.append(_raw_to_ocr_create(item, account_id=account.id, seq=len(bucket)))

        sorted_minutes = sorted(by_minute.keys())
        window = payload.ocr_reconcile_windows.get(pool_type)
        if window is not None:
            min_t, max_t, includes_page_1, includes_last_page = window
        else:
            min_t, max_t = sorted_minutes[0], sorted_minutes[-1]
            includes_page_1, includes_last_page = False, False

        # 情况 1：完整扫描（含第 1 页至末页）-> 对 [min_t, max_t] 区间做原子权威对齐
        if includes_page_1 and includes_last_page:
            existing_range = db.list_records_by_time_range(
                account.id,
                pool_type,
                start_at=min_t,
                end_at=max_t,
                source=RecordSource.OCR,
            )
            canonical_all: list[GachaRecordCreate] = []
            for minute_ts in sorted_minutes:
                canonical_all.extend(_reindex_minute_creates(by_minute[minute_ts]))

            ex_key = [
                (r.pulled_at, r.seq_in_batch, r.item_name, r.rarity, r.is_rate_up, r.banner_id)
                for r in existing_range
            ]
            in_key = [
                (r.pulled_at, r.seq_in_batch, r.item_name, r.rarity, r.is_rate_up, r.banner_id)
                for r in canonical_all
            ]
            if ex_key == in_key:
                total_skipped += len(canonical_all)
                continue

            # 按分钟统计已有交集以准确报告新增与跳过数
            ex_by_min: dict[str, list[tuple[str, int]]] = {}
            for r in existing_range:
                ex_by_min.setdefault(r.pulled_at, []).append((r.item_name, r.rarity))
            for minute_ts in sorted_minutes:
                in_sigs = [(r.item_name, r.rarity) for r in by_minute[minute_ts]]
                ov = _count_multiset_overlap(ex_by_min.get(minute_ts, ()), in_sigs)
                total_inserted += max(0, len(in_sigs) - ov)
                total_skipped += ov

            db.replace_ocr_records_atomic(
                account_id=account.id,
                pool_type=pool_type,
                delete_range=(min_t, max_t),
                new_records=canonical_all,
            )
            continue

        # 情况 2：部分扫描 / 单页扫描 -> 完整分钟权威替换，边界分钟重叠归并
        existing_range = db.list_records_by_time_range(
            account.id,
            pool_type,
            start_at=min_t,
            end_at=max_t,
            source=RecordSource.OCR,
        )
        existing_by_minute: dict[str, list[GachaRecord]] = {}
        for r in existing_range:
            existing_by_minute.setdefault(r.pulled_at, []).append(r)

        delete_minutes: list[str] = []
        to_write: list[GachaRecordCreate] = []

        for minute_ts in sorted_minutes:
            in_bucket = _reindex_minute_creates(by_minute[minute_ts])
            ex_bucket = existing_by_minute.get(minute_ts, [])

            is_complete = (
                (includes_page_1 and minute_ts > min_t)
                or (includes_last_page and minute_ts < max_t)
                or (min_t < minute_ts < max_t)
            )
            if is_complete:
                ex_min_key = [
                    (r.seq_in_batch, r.item_name, r.rarity, r.is_rate_up, r.banner_id)
                    for r in ex_bucket
                ]
                in_min_key = [
                    (r.seq_in_batch, r.item_name, r.rarity, r.is_rate_up, r.banner_id)
                    for r in in_bucket
                ]
                if ex_min_key == in_min_key:
                    total_skipped += len(in_bucket)
                    continue
                ov = _count_multiset_overlap(
                    [(r.item_name, r.rarity) for r in ex_bucket],
                    [(r.item_name, r.rarity) for r in in_bucket],
                )
                total_inserted += max(0, len(in_bucket) - ov)
                total_skipped += ov
                if ex_bucket:
                    delete_minutes.append(minute_ts)
                to_write.extend(in_bucket)
            else:
                incoming_is_newer = includes_page_1 and minute_ts == min_t
                merged, added, skipped, changed = _merge_boundary_minute(
                    ex_bucket,
                    in_bucket,
                    incoming_is_newer=incoming_is_newer,
                )
                total_inserted += added
                total_skipped += skipped
                if changed:
                    if ex_bucket:
                        delete_minutes.append(minute_ts)
                    to_write.extend(merged)

        if delete_minutes or to_write:
            db.replace_ocr_records_atomic(
                account_id=account.id,
                pool_type=pool_type,
                delete_minutes=delete_minutes,
                new_records=to_write,
            )

    return SyncPersistResult(
        account=account,
        total_fetched=len(payload.items),
        inserted=total_inserted,
        skipped_duplicates=total_skipped,
        early_stopped_pools=list(payload.early_stopped_pools),
        masked_source_hint=payload.masked_source_hint,
    )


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

    # OCR 分钟级采集载荷走专用窗口归并 + 边界重叠去重，防止跨页同分钟 seq 错位产生重复
    if (
        payload.source == RecordSource.OCR
        and payload.items
        and payload.ocr_reconcile_windows
    ):
        return _reconcile_ocr_payload_in_db(
            db=db,
            account=account,
            config=config,
            payload=payload,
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
