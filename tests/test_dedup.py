"""Phase 3 测试：同秒定序、词典/卡池补全与双重去重持久化引擎。"""

from __future__ import annotations

from pathlib import Path

from stella_gacha.collectors.base import CollectedPayload, RawPullRecord
from stella_gacha.collectors.dedup import (
    assign_batch_sequences,
    persist_collected_payload,
    prepare_and_dedup_records,
)
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    ItemType,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
)
from stella_gacha.paths import get_app_paths


def test_assign_batch_sequences_orders_reverse_ten_pull_by_remote_id() -> None:
    """HTTP 倒序返回的同秒十连抽应按 remote_id 升序稳定定序为 0..9。"""
    ts = "2025-10-29 21:05:00"
    reverse_items = [
        RawPullRecord(
            remote_id=str(1000 + i),
            pool_type=PoolType.LIMITED_TREKKER,
            item_name="希娅" if i == 5 else "星尘碎片",
            rarity=5 if i == 5 else 3,
            pulled_at=ts,
        )
        for i in range(10, 0, -1)
    ]

    sequenced = assign_batch_sequences(reverse_items)
    assert [seq for _, seq in sequenced] == list(range(10))
    assert [rec.remote_id for rec, _ in sequenced] == [str(1000 + i) for i in range(1, 11)]
    assert sequenced[4][0].item_name == "希娅"


def test_enrichment_and_double_dedup_persistence(tmp_path: Path) -> None:
    """校验繁体别名归一化、卡池/UP 自动补全、批内去重与二次入库 100% 幂等。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()

    items = [
        # 繁体别名 + 缺省 item_type/banner_id/is_rate_up
        RawPullRecord(
            remote_id="5001",
            pool_type=PoolType.LIMITED_TREKKER,
            item_name="希婭",
            item_type=ItemType.UNKNOWN,
            rarity=5,
            pulled_at="2025-10-29 21:05:00",
        ),
        # 同批重复 remote_id（应被批内去重拦截）
        RawPullRecord(
            remote_id="5001",
            pool_type=PoolType.LIMITED_TREKKER,
            item_name="希娅",
            rarity=5,
            pulled_at="2025-10-29 21:05:00",
        ),
        # 无 remote_id 的记录及其完全重复副本
        RawPullRecord(
            remote_id=None,
            pool_type=PoolType.LIMITED_DISC,
            item_name="瀲灩故池水",
            item_type=ItemType.UNKNOWN,
            rarity=5,
            pulled_at="2025-10-22 14:00:00",
            seq_in_batch=0,
        ),
        RawPullRecord(
            remote_id=None,
            pool_type=PoolType.LIMITED_DISC,
            item_name="潋滟故池水",
            item_type=ItemType.DISC,
            rarity=5,
            pulled_at="2025-10-22 14:00:00",
            seq_in_batch=0,
        ),
    ]

    prepared, pre_skipped = prepare_and_dedup_records(
        items=items,
        account_id=1,
        config=config,
        source=RecordSource.HTTP_CACHE,
    )
    assert len(prepared) == 2
    assert pre_skipped == 2

    disc_rec = next(r for r in prepared if r.pool_type == PoolType.LIMITED_DISC)
    trekker_rec = next(r for r in prepared if r.pool_type == PoolType.LIMITED_TREKKER)
    assert disc_rec.item_name == "潋滟故池水"
    assert disc_rec.item_type == ItemType.DISC
    assert disc_rec.banner_id == "20251020_chitose_disc"
    assert disc_rec.is_rate_up is True

    assert trekker_rec.item_name == "希娅"
    assert trekker_rec.item_type == ItemType.TREKKER
    assert trekker_rec.banner_id == "20251028_shia_trekker"
    assert trekker_rec.is_rate_up is True

    payload = CollectedPayload(
        uid="8800123",
        nickname="星塔测试号",
        region=Region.CN,
        source=RecordSource.HTTP_CACHE,
        masked_source_hint="https://api.example/gacha?authkey=****abcd",
        items=items,
    )

    with Database(tmp_path / "dedup.db") as db:
        first = persist_collected_payload(db=db, config=config, payload=payload)
        assert first.inserted == 2
        assert first.skipped_duplicates == 2
        assert first.account.uid == "8800123"

        # 二次重复写入必须 100% 幂等跳过
        second = persist_collected_payload(db=db, config=config, payload=payload)
        assert second.inserted == 0
        assert second.skipped_duplicates == 4
        assert len(db.list_records(RecordFilter(account_id=first.account.id))) == 2
