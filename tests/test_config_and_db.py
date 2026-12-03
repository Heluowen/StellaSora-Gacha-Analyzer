"""Phase 1 测试套件：配置文件校验、覆盖合并、词典/卡池解析与 SQLite 本地持久化层。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import CURRENT_SCHEMA_VERSION, Database
from stella_gacha.models.schema import (
    AccountCreate,
    GachaRecordCreate,
    ItemType,
    LuckSnapshotCreate,
    PityResetMode,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
    SsgfDocument,
)
from stella_gacha.paths import get_app_paths


def test_default_configs_load_and_validate(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    bundle = ConfigLoader(paths).load()

    # 校验公测默认卡池规则（2.0% 5★，旅人 160 共享硬保底 + 120 单池井，秘纹 120 保底）
    trekker_rule = bundle.rules.pools[PoolType.LIMITED_TREKKER]
    assert trekker_rule.rates == {5: 0.02, 4: 0.08, 3: 0.90}
    assert trekker_rule.rate_up_share_5star == 0.50
    assert trekker_rule.hard_pity == 160
    assert trekker_rule.hard_pity_carries_over is True
    assert trekker_rule.hard_pity_resets_on == PityResetMode.RATE_UP_5STAR
    assert trekker_rule.spark_threshold == 120
    assert trekker_rule.spark_carries_over is False
    assert trekker_rule.spark_resets_hard_pity is False

    disc_rule = bundle.rules.pools[PoolType.LIMITED_DISC]
    assert disc_rule.hard_pity == 120
    assert disc_rule.rate_up_share_5star == 0.75
    assert disc_rule.spark_threshold is None

    beginner_rule = bundle.rules.pools[PoolType.BEGINNER]
    assert beginner_rule.hard_pity == 30
    assert beginner_rule.max_pulls == 30

    # 校验 api_profile 配置加载成功
    assert bundle.api_profile.profile_name == "stella_sora_default"
    assert bundle.api_profile.pagination.pool_code_map[PoolType.LIMITED_TREKKER] == "11"
    assert "authkey" in bundle.api_profile.url_extraction.sensitive_query_params


def test_config_override_merge_validation_and_reset(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    loader = ConfigLoader(paths)

    # 合法局部覆盖：仅修改旅人池硬保底与消耗，其余默认字段保留
    override_path = loader.save_override(
        "rules",
        {
            "pull_cost": {"per_pull": 160},
            "pools": {"limited_trekker": {"hard_pity": 150}},
        },
    )
    assert override_path.exists()

    merged_bundle = loader.load()
    assert merged_bundle.rules.pull_cost.per_pull == 160
    assert merged_bundle.rules.pull_cost.currency_name == "青辉石"
    assert merged_bundle.rules.pools[PoolType.LIMITED_TREKKER].hard_pity == 150
    assert merged_bundle.rules.pools[PoolType.LIMITED_TREKKER].spark_threshold == 120

    # 非法覆盖（概率之和不为 1）应抛出 ValidationError 且不覆盖磁盘
    with pytest.raises(ValidationError):
        loader.save_override(
            "rules",
            {"pools": {"limited_trekker": {"rates": {"5": 0.5, "4": 0.5, "3": 0.5}}}},
        )
    assert loader.load().rules.pools[PoolType.LIMITED_TREKKER].hard_pity == 150

    # 重置恢复默认
    assert loader.reset_override("rules") is True
    assert loader.reset_override("rules") is False
    restored = loader.load()
    assert restored.rules.pull_cost.per_pull == 150
    assert restored.rules.pools[PoolType.LIMITED_TREKKER].hard_pity == 160


def test_item_lookup_banner_matching_and_rate_up_resolution(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    bundle = ConfigLoader(paths).load()

    # 简体名、繁体别名、英文别名、ID 均可命中同一词典项
    assert bundle.find_item("希娅") is not None
    assert bundle.find_item("希婭") == bundle.find_item("希娅")
    assert bundle.find_item("shia") == bundle.find_item("希娅")
    assert bundle.find_item("tk_shia") == bundle.find_item("希娅")
    assert bundle.find_item("瀲灩故池水") == bundle.find_item("潋滟故池水")
    assert bundle.find_item("不存在的神秘物品") is None

    # 卡池匹配与 UP/歪池判定
    chitose_banner = bundle.match_banner(PoolType.LIMITED_TREKKER, "2025-10-21 19:30:10")
    assert chitose_banner is not None
    assert chitose_banner.banner_id == "20251020_chitose_trekker"

    assert (
        bundle.resolve_is_rate_up(
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id=chitose_banner.banner_id,
            item_name="千都世",
            rarity=5,
        )
        is True
    )
    assert (
        bundle.resolve_is_rate_up(
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id=chitose_banner.banner_id,
            item_name="赤霞",
            rarity=5,
        )
        is False
    )
    # 别名同样可正确识别为 UP
    shia_banner = bundle.match_banner(PoolType.LIMITED_TREKKER, "2025-10-29 21:05:00")
    assert shia_banner is not None
    assert (
        bundle.resolve_is_rate_up(
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id=shia_banner.banner_id,
            item_name="希婭",
            rarity=5,
        )
        is True
    )
    # 常驻池与 3★ 返回 None
    assert (
        bundle.resolve_is_rate_up(
            pool_type=PoolType.STANDARD_TREKKER,
            banner_id=None,
            item_name="赤霞",
            rarity=5,
        )
        is None
    )
    assert (
        bundle.resolve_is_rate_up(
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id=chitose_banner.banner_id,
            item_name="星尘碎片",
            rarity=3,
        )
        is None
    )


def test_sample_ssgf_document_is_valid() -> None:
    paths = get_app_paths()
    sample_path = paths.assets_dir / "sample_gacha_ssgf.json"
    assert sample_path.exists()
    raw = json.loads(sample_path.read_text(encoding="utf-8"))
    doc = SsgfDocument.model_validate(raw)
    assert doc.info.uid == "100086001"
    assert len(doc.records) == 40
    dumped = doc.model_dump(by_alias=True)
    assert "list" in dumped and len(dumped["list"]) == 40


def test_database_accounts_crud_and_cascade(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    with Database(db_file) as db:
        assert db.schema_version == CURRENT_SCHEMA_VERSION

        acc1 = db.create_account(AccountCreate(uid="10001", nickname="大号", region=Region.CN))
        acc2 = db.create_account(
            AccountCreate(uid="10001", nickname="国际服", region=Region.GLOBAL)
        )
        assert acc1.id != acc2.id

        # 同一 (uid, region) 唯一约束
        with pytest.raises(sqlite3.IntegrityError):
            db.create_account(AccountCreate(uid="10001", nickname="重复", region=Region.CN))

        # get_or_create 幂等
        same = db.get_or_create_account(
            AccountCreate(uid="10001", nickname="忽略", region=Region.CN)
        )
        assert same.id == acc1.id

        # 更新账号昵称
        updated = db.update_account(acc1.id, nickname="星辉大号")
        assert updated is not None
        assert updated.nickname == "星辉大号"
        assert len(db.list_accounts()) == 2

        # 写入关联抽卡记录与欧非快照后删除账号，校验外键级联删除
        db.insert_records(
            [
                GachaRecordCreate(
                    account_id=acc1.id,
                    remote_id="r_1",
                    pool_type=PoolType.LIMITED_TREKKER,
                    item_name="千都世",
                    item_type=ItemType.TREKKER,
                    rarity=5,
                    is_rate_up=True,
                    pulled_at="2025-10-21 19:30:10",
                )
            ]
        )
        db.save_luck_snapshot(
            LuckSnapshotCreate(
                account_id=acc1.id,
                total_pulls=1,
                composite_score=88.5,
                grade="S",
                title="闪耀欧洲贵族",
                snapshot_data={"gold_score": 95.0},
            )
        )
        assert db.count_records(acc1.id) == 1
        assert len(db.list_luck_snapshots(acc1.id)) == 1

        assert db.delete_account(acc1.id) is True
        assert db.get_account(acc1.id) is None
        assert db.count_records(acc1.id) == 0
        assert db.list_luck_snapshots(acc1.id) == []


def test_database_records_dual_dedup_query_and_edit(tmp_path: Path) -> None:
    db_file = tmp_path / "records.db"
    with Database(db_file) as db:
        acc1 = db.create_account(AccountCreate(uid="20001", nickname="旅人一号"))
        acc2 = db.create_account(AccountCreate(uid="20002", nickname="旅人二号"))

        # 1. 批量写入含同秒十连序号与 remote_id 的记录
        batch = [
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id="900001",
                pool_type=PoolType.LIMITED_TREKKER,
                banner_id="20251028_shia_trekker",
                item_name="星尘碎片",
                item_type=ItemType.DISC,
                rarity=3,
                pulled_at="2025-10-29 21:05:00",
                seq_in_batch=0,
            ),
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id="900002",
                pool_type=PoolType.LIMITED_TREKKER,
                banner_id="20251028_shia_trekker",
                item_name="希娅",
                item_type=ItemType.TREKKER,
                rarity=5,
                is_rate_up=True,
                pulled_at="2025-10-29 21:05:00",
                seq_in_batch=1,
            ),
            # 无 remote_id 的导入记录
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id=None,
                pool_type=PoolType.LIMITED_DISC,
                banner_id="20251028_shia_disc",
                item_name="波光漫游",
                item_type=ItemType.DISC,
                rarity=5,
                is_rate_up=True,
                pulled_at="2025-10-29 21:10:00",
                seq_in_batch=0,
                source=RecordSource.IMPORT,
            ),
        ]
        res1 = db.insert_records(batch)
        assert res1.total == 3
        assert res1.inserted == 3
        assert res1.skipped_duplicates == 0

        # 2. 双重去重验证：
        #    (a) 同 remote_id 但时间戳不同（record_hash 不同）-> 被 (account_id, remote_id) 拦截
        #    (b) 无 remote_id 但内容一致 -> 被 record_hash 拦截
        #    (c) 无 remote_id 且内容不同 -> 允许多个 NULL remote_id 入库
        #    (d) 不同账号使用相同 remote_id -> 允许入库
        dup_batch = [
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id="900002",
                pool_type=PoolType.LIMITED_TREKKER,
                item_name="希娅",
                item_type=ItemType.TREKKER,
                rarity=5,
                pulled_at="2025-10-29 21:05:01",
                seq_in_batch=9,
            ),
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id=None,
                pool_type=PoolType.LIMITED_DISC,
                item_name="波光漫游",
                item_type=ItemType.DISC,
                rarity=5,
                pulled_at="2025-10-29 21:10:00",
                seq_in_batch=0,
                source=RecordSource.IMPORT,
            ),
            GachaRecordCreate(
                account_id=acc1.id,
                remote_id=None,
                pool_type=PoolType.LIMITED_DISC,
                item_name="微风协奏",
                item_type=ItemType.DISC,
                rarity=4,
                pulled_at="2025-10-29 21:10:00",
                seq_in_batch=1,
                source=RecordSource.IMPORT,
            ),
            GachaRecordCreate(
                account_id=acc2.id,
                remote_id="900002",
                pool_type=PoolType.LIMITED_TREKKER,
                item_name="希娅",
                item_type=ItemType.TREKKER,
                rarity=5,
                pulled_at="2025-10-29 21:05:00",
                seq_in_batch=0,
            ),
        ]
        res2 = db.insert_records(dup_batch)
        assert res2.total == 4
        assert res2.inserted == 2
        assert res2.skipped_duplicates == 2

        # 3. 检索排序、筛选与已有集合查询
        assert db.get_existing_remote_ids(acc1.id, pool_type=PoolType.LIMITED_TREKKER) == {
            "900001",
            "900002",
        }
        assert len(db.get_existing_hashes(acc1.id)) == 4

        trekker_rows = db.list_records(
            RecordFilter(account_id=acc1.id, pool_type=PoolType.LIMITED_TREKKER)
        )
        assert [r.item_name for r in trekker_rows] == ["星尘碎片", "希娅"]

        five_stars = db.list_records(RecordFilter(account_id=acc1.id, rarity=5, keyword="波光"))
        assert len(five_stars) == 1
        assert five_stars[0].item_name == "波光漫游"

        # 4. 单条修正与删除
        target = five_stars[0]
        edited = db.update_record(target.id, is_rate_up=False, update_is_rate_up=True)
        assert edited is not None
        assert edited.is_rate_up is False
        assert db.delete_record(target.id) is True
        assert db.count_records(acc1.id) == 3


def test_database_snapshots_settings_and_backup(tmp_path: Path) -> None:
    db_file = tmp_path / "main.db"
    backup_file = tmp_path / "backups" / "backup.db"

    with Database(db_file) as db:
        acc = db.create_account(AccountCreate(uid="30001", nickname="快照测试"))
        snap1 = db.save_luck_snapshot(
            LuckSnapshotCreate(
                account_id=acc.id,
                total_pulls=60,
                composite_score=52.3,
                grade="B",
                title="祥和平稳亚洲人",
                snapshot_data={"gold": 50.0, "up": 55.0},
            )
        )
        snap2 = db.save_luck_snapshot(
            LuckSnapshotCreate(
                account_id=acc.id,
                total_pulls=120,
                composite_score=84.1,
                grade="S",
                title="闪耀欧洲贵族",
                snapshot_data={"gold": 86.0, "up": 81.0},
            )
        )
        assert len(db.list_luck_snapshots(acc.id)) == 2
        latest = db.get_latest_luck_snapshot(acc.id)
        assert latest is not None
        assert latest.id == snap2.id
        assert snap1.id < snap2.id

        # 设置 KV 存取
        db.set_setting("theme", "dark")
        db.set_setting("game_dir", {"path": "D:/Games/StellaSora"})
        assert db.get_setting("theme") == "dark"
        assert db.get_setting("game_dir") == {"path": "D:/Games/StellaSora"}
        assert db.get_setting("missing", "fallback") == "fallback"
        db.set_setting("theme", "light")
        assert db.get_setting("theme") == "light"

        # 在线备份验证
        db.backup_to(backup_file)
        assert backup_file.exists()

    with Database(backup_file) as backup_db:
        accounts = backup_db.list_accounts()
        assert len(accounts) == 1
        assert accounts[0].uid == "30001"
        assert backup_db.get_setting("theme") == "light"
        assert len(backup_db.list_luck_snapshots(accounts[0].id)) == 2
