"""Phase 2 战报长图测试：验证空样本、样例档案与大量五星场景下的高清 PNG 渲染输出。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PIL import Image

from stella_gacha.analytics.luck_engine import LuckEngine
from stella_gacha.analytics.share_card import (
    CANVAS_WIDTH,
    ShareCardRenderer,
    extract_icon_from_pe_readonly,
    load_game_brand_icon,
)
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.schema import (
    Account,
    GachaRecord,
    ItemType,
    PoolType,
    RecordSource,
    Region,
    SsgfDocument,
    compute_record_hash,
)
from stella_gacha.paths import get_app_paths


def _load_sample_records(paths_root: Path) -> list[GachaRecord]:
    sample_path = paths_root / "assets" / "sample_gacha_ssgf.json"
    doc = SsgfDocument.model_validate(json.loads(sample_path.read_text(encoding="utf-8")))
    records: list[GachaRecord] = []
    for idx, item in enumerate(doc.records, start=1):
        records.append(
            GachaRecord(
                id=idx,
                account_id=1,
                remote_id=item.remote_id,
                pool_type=item.pool_type,
                banner_id=item.banner_id,
                item_name=item.item_name,
                item_type=item.item_type,
                rarity=item.rarity,
                is_rate_up=item.is_rate_up,
                pulled_at=item.pulled_at,
                seq_in_batch=item.seq_in_batch,
                record_hash=compute_record_hash(
                    account_id=1,
                    pool_type=item.pool_type,
                    pulled_at=item.pulled_at,
                    seq_in_batch=item.seq_in_batch,
                    item_name=item.item_name,
                    rarity=item.rarity,
                ),
                source=RecordSource.IMPORT,
                created_at=item.pulled_at,
            )
        )
    return records


def test_render_share_card_for_sample_and_empty_accounts(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    engine = LuckEngine(config, simulations=10_000, seed=42)
    renderer = ShareCardRenderer()

    account = Account(
        id=1,
        uid="100086001",
        nickname="星辉旅人测试号",
        region=Region.CN,
        created_at="2025-10-20 12:00:00",
    )

    # 1. 空样本战报渲染
    empty_out = tmp_path / "empty_report.png"
    renderer.render_to_file(
        engine.evaluate([]),
        empty_out,
        account=account,
        generated_at="2026-01-20 20:00",
    )
    assert empty_out.exists()
    with Image.open(empty_out) as img:
        assert img.format == "PNG"
        assert img.width == CANVAS_WIDTH
        assert 680 <= img.height <= 900

    # 2. 示例存档战报渲染
    sample_records = _load_sample_records(paths.root_dir)
    sample_report = engine.evaluate(sample_records)
    sample_out = tmp_path / "sample_report.png"
    renderer.render_to_file(
        sample_report,
        sample_out,
        account=account,
        generated_at="2026-01-20 20:00",
    )
    assert sample_out.exists()
    assert sample_out.stat().st_size > 30_000
    with Image.open(sample_out) as img:
        assert img.format == "PNG"
        assert img.width == CANVAS_WIDTH
        assert 800 <= img.height <= 1150


def test_render_share_card_truncates_many_five_stars_gracefully(tmp_path: Path) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    engine = LuckEngine(config, simulations=5_000, seed=7)
    renderer = ShareCardRenderer(max_five_star_rows=10)

    # 构造 15 个五星记录验证省略提示与动态高度不溢出
    records: list[GachaRecord] = []
    rec_id = 1
    for i in range(15):
        day = 10 + (i % 15)
        for j in range(12):
            rarity = 5 if j == 11 else (4 if j == 5 else 3)
            name = "希娅" if rarity == 5 else ("杏子" if rarity == 4 else "星尘碎片")
            ts = f"2025-11-{day:02d} 18:{i:02d}:00"
            records.append(
                GachaRecord(
                    id=rec_id,
                    account_id=1,
                    remote_id=str(rec_id),
                    pool_type=PoolType.LIMITED_TREKKER,
                    banner_id="20251028_shia_trekker",
                    item_name=name,
                    item_type=ItemType.TREKKER if rarity >= 4 else ItemType.DISC,
                    rarity=rarity,
                    is_rate_up=(i % 3 != 0) if rarity == 5 else None,
                    pulled_at=ts,
                    seq_in_batch=j,
                    record_hash=compute_record_hash(
                        account_id=1,
                        pool_type=PoolType.LIMITED_TREKKER,
                        pulled_at=ts,
                        seq_in_batch=j,
                        item_name=name,
                        rarity=rarity,
                    ),
                    source=RecordSource.OCR,
                    created_at=ts,
                )
            )
            rec_id += 1

    out_path = tmp_path / "many_gold.png"
    renderer.render_to_file(engine.evaluate(records), out_path, generated_at="2026-01-20 20:00")
    assert out_path.exists()
    with Image.open(out_path) as img:
        assert img.width == CANVAS_WIDTH
        assert 1050 <= img.height <= 1450


def test_game_icon_loader_safety_and_fallback(monkeypatch: Any, tmp_path: Path) -> None:
    """校验 PE 图标只读提取的安全边界（拦截 UNC/非白名单可执行文件）及内置图标回退。"""
    import stella_gacha.analytics.share_card as share_card_mod

    assert extract_icon_from_pe_readonly(Path(r"\\attacker.invalid\share\xtlr.exe")) is None
    assert extract_icon_from_pe_readonly(Path(r"C:\Windows\System32\notepad.exe")) is None

    # 模拟未安装游戏环境：应干净回退至内置 assets/stella_gacha.ico
    monkeypatch.setattr(share_card_mod, "discover_local_game_executables", lambda: [])
    ico = load_game_brand_icon(use_cache=False)
    assert ico is not None
    assert ico.width >= 32 and ico.height >= 32

    # 模拟完全无外部图标资源时，渲染器仍可通过矢量兜底正常出图
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    monkeypatch.setattr(share_card_mod, "load_game_brand_icon", lambda **_kw: None)
    img = ShareCardRenderer().render(LuckEngine(config, simulations=500).evaluate([]))
    assert img.width == CANVAS_WIDTH


def test_item_icon_registry_lookup_override_and_fallback(tmp_path: Path) -> None:
    """校验全量旅人/秘纹图标匹配、别名归一化、用户目录优先覆盖与圆形首字兜底。"""
    from stella_gacha.analytics.item_icons import ItemIconRegistry

    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    user_dir = tmp_path / "user_icons"
    reg = ItemIconRegistry(
        items=list(config.items.items),
        bundled_dir=paths.bundled_icons_dir,
        user_dir=user_dir,
    )

    # 1. 内置图标全量覆盖：标准名、全半角括号别名、WIKI 桥接别名及最新秘纹均能命中
    assert reg.resolve_icon_path("尘沙(源初)", ItemType.TREKKER) is not None
    assert reg.resolve_icon_path("菈露（圣夜）", ItemType.TREKKER) is not None
    assert reg.resolve_icon_path("鹿鸣", ItemType.DISC) is not None
    assert reg.resolve_icon_path("指引前路的启明星", ItemType.DISC) is not None
    assert reg.resolve_icon_path("乐在其中", ItemType.DISC) is not None
    assert len(list(paths.bundled_icons_dir.glob("*.png"))) >= 145

    # 2. 用户目录覆盖优先级高于内置目录
    user_dir.mkdir(parents=True, exist_ok=True)
    custom_png = user_dir / "tk_shia.png"
    Image.new("RGBA", (64, 64), (10, 220, 120, 255)).save(custom_png, format="PNG")
    reg.clear_cache()
    resolved = reg.resolve_icon_path("希娅", ItemType.TREKKER)
    assert resolved == custom_png
    avatar = reg.render_circular_avatar("希娅", size=40, item_type=ItemType.TREKKER, rarity=5)
    assert avatar.size == (40, 40)
    assert avatar.getpixel((0, 0))[3] == 0  # 圆角外透明
    center_px = avatar.getpixel((20, 20))
    assert center_px[1] > 180 and center_px[0] < 60  # 命中绿色用户覆盖图

    # 3. 未知角色安全渲染圆形首字兜底徽标
    fallback = reg.render_circular_avatar(
        "未来新旅人", size=36, item_type=ItemType.TREKKER, rarity=5
    )
    assert fallback.size == (36, 36)
    assert fallback.getpixel((0, 0))[3] == 0
    assert fallback.getpixel((18, 18))[3] > 200


def test_import_icon_pack_zip_valid_and_security_guards(tmp_path: Path) -> None:
    """校验图标包导入功能与防 Zip-Slip、防非法文件/UNC 路径拦截。"""
    import io
    import zipfile

    import pytest

    from stella_gacha.analytics.item_icons import import_icon_pack_zip

    buf = io.BytesIO()
    Image.new("RGBA", (96, 64), (80, 120, 250, 255)).save(buf, format="PNG")
    valid_png = buf.getvalue()

    zip_path = tmp_path / "pack.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("icons/tk_custom_star.png", valid_png)
        zf.writestr("../../evil_escape.png", valid_png)
        zf.writestr("notes.txt", b"not an image")
        zf.writestr("corrupt.png", b"broken-bytes")

    dest = tmp_path / "imported_icons"
    imported = import_icon_pack_zip(zip_path, dest)
    assert imported == 1
    saved = dest / "tk_custom_star.png"
    assert saved.is_file()
    with Image.open(saved) as im:
        assert im.size == (128, 128)
    assert not (dest / "evil_escape.png").exists()
    assert not (tmp_path / "evil_escape.png").exists()

    with pytest.raises(ValueError):
        import_icon_pack_zip(Path(r"\\attacker.invalid\share\pack.zip"), dest)
