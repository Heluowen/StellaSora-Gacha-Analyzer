"""安全审计回归测试：覆盖 SEC-01~SEC-08 全部安全防线，确保永不回归。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import ValidationError

from stella_gacha.analytics.luck_engine import LuckEngine
from stella_gacha.analytics.share_card import ShareCardRenderer
from stella_gacha.collectors.base import CollectorError
from stella_gacha.collectors.file_io import (
    _neutralize_csv_cell,
    export_ssgf_json,
    import_csv,
    import_ssgf_json,
)
from stella_gacha.collectors.ocr_collector import import_gacha_screenshots
from stella_gacha.collectors.window_capture import (
    _is_allowed_window_candidate,
    _resolve_trusted_relaunch_spec,
)
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecordCreate,
    PoolType,
    Region,
    SsgfInfo,
)
from stella_gacha.paths import (
    DATA_DIR_ENV_VAR,
    get_app_paths,
    is_unc_or_device_path,
    sanitize_filename_token,
)
from stella_gacha.ui.scaling import read_persisted_ui_scale


def test_file_io_dos_limits(tmp_path: Path) -> None:
    """校验 SSGF/CSV 文件体积与条数安全上限防 DoS 拦截。"""
    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()

    ssgf_file = tmp_path / "too_many.json"
    ssgf_file.write_text(
        json.dumps(
            {
                "info": {
                    "uid": "1001",
                    "exported_at": "2025-10-20 12:00:00",
                },
                "list": [
                    {
                        "pool_type": "limited_trekker",
                        "item_name": "星尘碎片",
                        "rarity": 3,
                        "pulled_at": "2025-10-20 12:00:00",
                        "seq_in_batch": i,
                    }
                    for i in range(5)
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CollectorError, match="超过安全上限"):
        import_ssgf_json(ssgf_file, max_records=3)
    with pytest.raises(CollectorError, match="体积过大"):
        import_ssgf_json(ssgf_file, max_file_bytes=32)

    csv_file = tmp_path / "too_many.csv"
    csv_file.write_text(
        "pulled_at,pool_type,item_name,rarity\n"
        + "2025-10-20 12:00:00,limited_trekker,星尘碎片,3\n" * 6,
        encoding="utf-8",
    )
    with pytest.raises(CollectorError, match="超过安全上限"):
        import_csv(csv_file, config, max_records=4)
    with pytest.raises(CollectorError, match="体积过大"):
        import_csv(csv_file, config, max_file_bytes=32)


def test_uid_sanitization_privacy_and_sqlite_thread_lock(tmp_path: Path) -> None:
    """校验文件名清洗、UID 路径穿越拦截、战报隐藏 UID 渲染与 SQLite RLock 并发安全。"""
    assert sanitize_filename_token("../../evil\\uid:01") == "evil_uid_01"
    assert sanitize_filename_token("...") == "account"
    with pytest.raises(ValidationError, match="非法路径字符"):
        AccountCreate(uid="../../pwn")
    with pytest.raises(ValidationError, match="非法路径字符"):
        SsgfInfo(uid="..\\pwn", exported_at="2025-10-20 12:00:00")

    paths = get_app_paths(data_dir=tmp_path / "data")
    config = ConfigLoader(paths).load()
    report = LuckEngine(config, simulations=2_000).evaluate([])
    acct = Account(
        id=1,
        uid="100086001",
        nickname="隐私测试",
        region=Region.CN,
        created_at="2025-10-20 12:00:00",
    )
    out = tmp_path / "hidden_uid.png"
    ShareCardRenderer().render_to_file(report, out, account=acct, hide_uid=True)
    assert out.exists()

    with Database(tmp_path / "threaded.db") as db:
        acc = db.create_account(AccountCreate(uid="thread_1", nickname="并发测试"))
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                db.insert_records(
                    [
                        GachaRecordCreate(
                            account_id=acc.id,
                            remote_id=f"thr_{idx}",
                            pool_type=PoolType.LIMITED_TREKKER,
                            item_name="星尘碎片",
                            rarity=3,
                            pulled_at="2025-10-20 12:00:00",
                            seq_in_batch=idx,
                        )
                    ]
                )
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        assert db.count_records(acc.id) == 16


def test_sec02_ocr_screenshot_resource_and_bomb_limits(tmp_path: Path) -> None:
    """SEC-02: 校验截图批量导入的文件数、字节体积、像素上限、UNC 拦截与损坏文件兜底。"""
    config = ConfigLoader(get_app_paths(data_dir=tmp_path / "data")).load()
    img_path = tmp_path / "shot.png"
    Image.new("RGB", (200, 120), (30, 40, 60)).save(img_path)

    with pytest.raises(CollectorError, match="超过安全上限"):
        import_gacha_screenshots([img_path, img_path, img_path], config=config, max_files=2)

    with pytest.raises(CollectorError, match="体积过大"):
        import_gacha_screenshots([img_path], config=config, max_file_bytes=64)

    with pytest.raises(CollectorError, match="超过安全像素上限"):
        import_gacha_screenshots([img_path], config=config, max_pixels=10_000)

    with pytest.raises(CollectorError, match="UNC"):
        import_gacha_screenshots([r"\\attacker.invalid\share\shot.png"], config=config)

    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not-a-valid-png-header")
    with pytest.raises(CollectorError, match="无法安全解析"):
        import_gacha_screenshots([broken], config=config)


def test_sec03_sec05_win32_trusted_relaunch_and_window_spoof_guard(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """SEC-03 + SEC-05: 验证提权重启锚定受信任目录与 -P -s 参数，并阻止浏览器/编辑器标题伪造。"""
    # 即使当前工作目录切换至任意外部临时目录，重启工作目录仍必须锚定项目根目录
    monkeypatch.chdir(tmp_path)
    spec = _resolve_trusted_relaunch_spec()
    assert spec is not None
    exe, params, cwd = spec
    assert Path(exe).is_file()
    assert "-P" in params and "-s" in params and "-m stella_gacha" in params
    assert Path(cwd).resolve() == get_app_paths().root_dir.resolve()

    # 窗口匹配白名单与防误点黑名单校验
    assert _is_allowed_window_candidate("xtlr.exe", "星塔旅人") == (True, True)
    assert _is_allowed_window_candidate("chrome.exe", "星塔旅人 - 抽卡攻略") == (False, False)
    assert _is_allowed_window_candidate("msedge.exe", "Stella Sora GitHub") == (False, False)
    assert _is_allowed_window_candidate("code.exe", "星塔旅人项目") == (False, False)
    assert _is_allowed_window_candidate("powershell.exe", "星塔旅人") == (False, False)
    assert _is_allowed_window_candidate("GameLauncher.exe", "星塔旅人") == (False, False)
    assert _is_allowed_window_candidate("unknown.exe", "星塔旅人抽卡分析仪") == (False, False)


def test_sec04_sec06_sec07_sec08_uri_csv_unc_and_config_guards(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """SEC-04/06/07/08: SQLite 特殊字符只读 URI 编码、CSV 前导空白中和、UNC 拦截与配置上限。"""
    # SEC-04: 目录名含 # 与 % 时，标准 URI 编码仍能安全读取持久化的 ui_scale
    weird_dir = tmp_path / "dir#1%20test"
    weird_dir.mkdir(parents=True, exist_ok=True)
    db_path = weird_dir / "stella_gacha.db"
    with Database(db_path) as db:
        db.set_setting("ui_scale", 1.25)
    assert read_persisted_ui_scale(db_path) == 1.25
    assert read_persisted_ui_scale(Path(r"\\attacker.invalid\share\stella_gacha.db")) == 1.0

    # SEC-06: CSV 公式中和拦截前导空格、制表符、换行与非纯数字减号
    for dangerous in ("=1+1", " =1+1", "\n=1+1", "  +HYPERLINK(1)", "  -cmd|x", "\t@SUM(A1)"):
        assert _neutralize_csv_cell(dangerous).startswith("'")
    assert _neutralize_csv_cell("-42") == "-42"
    assert _neutralize_csv_cell("-3.14") == "-3.14"
    assert _neutralize_csv_cell("优叶") == "优叶"

    # SEC-07: STELLA_GACHA_DATA_DIR / backup_to / file_io 拦截 UNC 网络路径
    assert is_unc_or_device_path(r"\\attacker.invalid\share") is True
    assert is_unc_or_device_path("//attacker.invalid/share") is True
    monkeypatch.setenv(DATA_DIR_ENV_VAR, r"\\attacker.invalid\share")
    safe_paths = get_app_paths()
    assert not is_unc_or_device_path(safe_paths.data_dir)

    with Database(tmp_path / "b.db") as db, pytest.raises(ValueError, match="UNC"):
        db.backup_to(r"\\attacker.invalid\share\backup.db")

    acc = Account(
        id=1,
        uid="990012345",
        nickname="测试",
        region=Region.CN,
        created_at="2025-10-20 12:00:00",
    )
    with pytest.raises(CollectorError, match="UNC"):
        export_ssgf_json(account=acc, records=[], output_path=r"\\attacker.invalid\share\x.json")

    # SEC-08: 配置文件读取超过 max_bytes 安全上限被拦截
    big_cfg = tmp_path / "huge.json"
    big_cfg.write_text('{"a": "' + ("x" * 2048) + '"}', encoding="utf-8")
    with pytest.raises(ValueError, match="安全上限"):
        ConfigLoader._read_json(big_cfg, max_bytes=128)
