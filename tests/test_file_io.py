"""Phase 3 测试：SSGF v1 JSON 与 UTF-8-BOM CSV 无损往返导入导出。"""

from __future__ import annotations

from pathlib import Path

from stella_gacha.collectors.dedup import persist_collected_payload
from stella_gacha.collectors.file_io import (
    export_csv,
    export_ssgf_json,
    import_csv,
    import_ssgf_json,
)
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import AccountCreate, PoolType, RecordFilter
from stella_gacha.paths import get_app_paths


def test_ssgf_json_and_csv_lossless_roundtrip(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    sample_path = paths.assets_dir / "sample_gacha_ssgf.json"

    # 1. 导入内置示例 SSGF 档案 -> 写入数据库 A
    imported = import_ssgf_json(sample_path)
    assert imported.uid == "100086001"
    assert len(imported.items) == 40

    with Database(tmp_path / "db_a.db") as db_a:
        res_a = persist_collected_payload(db=db_a, config=config, payload=imported)
        assert res_a.inserted == 40
        rows_a = db_a.list_records(RecordFilter(account_id=res_a.account.id))

        # 导出为新 SSGF JSON 与 Excel 友好 CSV
        ssgf_out = export_ssgf_json(
            account=res_a.account,
            records=rows_a,
            output_path=tmp_path / "out.ssgf.json",
            exported_at="2026-12-02 20:00:00",
        )
        csv_out = export_csv(
            records=rows_a,
            config=config,
            output_path=tmp_path / "out.csv",
        )

    # 2. 校验 CSV 携带 UTF-8 BOM（Excel 不乱码）且包含五星间隔列
    raw_csv_bytes = csv_out.read_bytes()
    assert raw_csv_bytes.startswith(b"\xef\xbb\xbf")
    csv_text = raw_csv_bytes.decode("utf-8-sig")
    assert "pulls_since_last_5star" in csv_text
    assert "希娅" in csv_text

    # 3. 从导出的 SSGF JSON 重新导入数据库 B -> 校验完全一致
    with Database(tmp_path / "db_b.db") as db_b:
        re_ssgf = import_ssgf_json(ssgf_out)
        res_b = persist_collected_payload(db=db_b, config=config, payload=re_ssgf)
        assert res_b.inserted == 40
        rows_b = db_b.list_records(RecordFilter(account_id=res_b.account.id))
        expected_sig = [
            (r.pulled_at, r.pool_type, r.item_name, r.rarity, r.is_rate_up) for r in rows_a
        ]
        assert [
            (r.pulled_at, r.pool_type, r.item_name, r.rarity, r.is_rate_up) for r in rows_b
        ] == expected_sig

    # 4. 从导出的 CSV 重新导入数据库 C -> 校验完全一致
    with Database(tmp_path / "db_c.db") as db_c:
        acct_c = db_c.create_account(AccountCreate(uid="csv_user", nickname="CSV用户"))
        re_csv = import_csv(csv_out, config)
        res_c = persist_collected_payload(
            db=db_c, config=config, payload=re_csv, target_account=acct_c
        )
        assert res_c.inserted == 40
        rows_c = db_c.list_records(RecordFilter(account_id=acct_c.id))
        assert [
            (r.pulled_at, r.pool_type, r.item_name, r.rarity, r.is_rate_up) for r in rows_c
        ] == expected_sig


def test_import_minimal_handcrafted_csv_with_chinese_pool_names(tmp_path: Path) -> None:
    """兼容玩家手工编写的精简 4 列中文卡池名 CSV，自动补全类型、卡池与 UP 标记。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    mini_csv = tmp_path / "mini.csv"
    mini_csv.write_text(
        "pulled_at,pool_type,item_name,rarity\n"
        "2025-10-21 15:00:00,旅人限时招募,千都世,5\n"
        "2025-10-21 15:00:00,旅人限时招募,赤霞,5\n",
        encoding="utf-8",
    )

    payload = import_csv(mini_csv, config)
    with Database(tmp_path / "mini.db") as db:
        acct = db.create_account(AccountCreate(uid="manual1"))
        res = persist_collected_payload(db=db, config=config, payload=payload, target_account=acct)
        assert res.inserted == 2
        rows = db.list_records(RecordFilter(account_id=acct.id, pool_type=PoolType.LIMITED_TREKKER))
        assert len(rows) == 2
        assert rows[0].item_name == "千都世"
        assert rows[0].is_rate_up is True
        assert rows[1].item_name == "赤霞"
        assert rows[1].is_rate_up is False
