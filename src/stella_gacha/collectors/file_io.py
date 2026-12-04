"""开放格式 SSGF v1 JSON 与 Excel 友好 UTF-8-BOM CSV 无损导入导出适配器。"""

from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from stella_gacha import __version__
from stella_gacha.analytics.stats import StatsEngine
from stella_gacha.collectors.base import CollectedPayload, CollectorError, RawPullRecord
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import (
    TIMESTAMP_FORMAT,
    Account,
    GachaRecord,
    ItemType,
    PoolType,
    RecordSource,
    SsgfDocument,
    SsgfInfo,
    SsgfRecordItem,
)
from stella_gacha.paths import is_unc_or_device_path, restrict_path_to_current_user

_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r", "\n")


def _neutralize_csv_cell(value: str) -> str:
    """中和潜在 Excel/Calc 公式与 DDE 注入（含前导空格、制表符、回车换行与非纯数字减号）。"""
    if not value:
        return value
    if value.startswith(_FORMULA_PREFIXES):
        return f"'{value}"
    stripped = value.lstrip(" \t\r\n")
    if not stripped:
        return value
    if stripped.startswith(("=", "+", "@")):
        return f"'{value}"
    if stripped.startswith("-"):
        # 允许纯负数如 -1 或 -3.5，拦截 -cmd|... / " -1+2" 等公式形态
        tail = stripped[1:]
        if not (tail.isdigit() or (tail.count(".") == 1 and tail.replace(".", "").isdigit())):
            return f"'{value}"
    return value

CSV_HEADERS = [
    "pulled_at",
    "pool_type",
    "pool_name",
    "banner_id",
    "item_name",
    "item_type",
    "rarity",
    "is_rate_up",
    "pulls_since_last_5star",
    "seq_in_batch",
    "remote_id",
]

MAX_IMPORT_FILE_BYTES = 64 * 1024 * 1024  # 64 MB 单文件导入上限（防本地 DoS）
MAX_IMPORT_RECORDS = 200_000  # 单次导入最大记录条数上限


def export_ssgf_json(
    *,
    account: Account,
    records: Sequence[GachaRecord],
    output_path: Path | str,
    exported_at: str | None = None,
) -> Path:
    """将指定账号的全部本地记录导出为开放标准 SSGF v1 JSON 文件。"""
    if is_unc_or_device_path(output_path):
        raise CollectorError("安全拦截：导出路径禁止使用 UNC 网络路径或设备路径。")
    dest = Path(output_path)
    if dest.is_symlink():
        raise CollectorError("安全拦截：导出目标不能是符号链接。")
    dest.parent.mkdir(parents=True, exist_ok=True)

    ordered = sorted(records, key=lambda r: (r.pulled_at, r.seq_in_batch, r.id))
    doc = SsgfDocument(
        info=SsgfInfo(
            ssgf_version="1.0",
            uid=account.uid,
            nickname=account.nickname,
            region=account.region,
            exported_at=exported_at or datetime.now().strftime(TIMESTAMP_FORMAT),
            export_app="StellaSora-Gacha-Analyzer",
            export_app_version=__version__,
        ),
        records=[
            SsgfRecordItem(
                remote_id=r.remote_id,
                pool_type=r.pool_type,
                banner_id=r.banner_id,
                item_name=r.item_name,
                item_type=r.item_type,
                rarity=r.rarity,
                is_rate_up=r.is_rate_up,
                pulled_at=r.pulled_at,
                seq_in_batch=r.seq_in_batch,
            )
            for r in ordered
        ],
    )
    payload = doc.model_dump(mode="json", by_alias=True)
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    restrict_path_to_current_user(dest)
    return dest


def import_ssgf_json(
    file_path: Path | str,
    *,
    max_file_bytes: int = MAX_IMPORT_FILE_BYTES,
    max_records: int = MAX_IMPORT_RECORDS,
) -> CollectedPayload:
    """从 SSGF v1 JSON 文件解析并校验为统一 CollectedPayload（带文件大小与条目上限防护）。"""
    if is_unc_or_device_path(file_path):
        raise CollectorError("安全拦截：导入路径禁止使用 UNC 网络路径或设备路径。")
    src = Path(file_path)
    if src.is_symlink():
        raise CollectorError("安全拦截：禁止导入符号链接文件。")
    if not src.is_file():
        raise CollectorError(f"导入文件不存在: {src}")
    file_size = src.stat().st_size
    if file_size > max_file_bytes:
        raise CollectorError(
            f"SSGF 文件体积过大（{file_size // (1024 * 1024)} MB），"
            f"超过安全上限 {max_file_bytes // (1024 * 1024)} MB。"
        )
    try:
        raw = json.loads(src.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            raw_list = raw.get("list") or raw.get("records")
            if isinstance(raw_list, list) and len(raw_list) > max_records:
                raise CollectorError(
                    f"SSGF 文件记录条数（{len(raw_list):,}）超过安全上限 {max_records:,} 条。"
                )
        doc = SsgfDocument.model_validate(raw)
        items = [
            RawPullRecord(
                remote_id=item.remote_id,
                pool_type=item.pool_type,
                banner_id=item.banner_id,
                item_name=item.item_name,
                item_type=item.item_type,
                rarity=item.rarity,
                is_rate_up=item.is_rate_up,
                pulled_at=item.pulled_at,
                seq_in_batch=item.seq_in_batch,
            )
            for item in doc.records
        ]
    except CollectorError:
        raise
    except Exception as exc:
        raise CollectorError(f"SSGF JSON 文件解析失败: {exc}") from exc

    return CollectedPayload(
        uid=doc.info.uid,
        nickname=doc.info.nickname,
        region=doc.info.region,
        source=RecordSource.IMPORT,
        masked_source_hint=src.name,
        items=items,
    )


def export_csv(
    *,
    records: Sequence[GachaRecord],
    config: ConfigBundle,
    output_path: Path | str,
) -> Path:
    """导出为 Excel 双击无乱码的 UTF-8-BOM CSV（附带每个五星的出金间隔抽数）。"""
    if is_unc_or_device_path(output_path):
        raise CollectorError("安全拦截：导出路径禁止使用 UNC 网络路径或设备路径。")
    dest = Path(output_path)
    if dest.is_symlink():
        raise CollectorError("安全拦截：导出目标不能是符号链接。")
    dest.parent.mkdir(parents=True, exist_ok=True)

    stats = StatsEngine(config).analyze_account(records)
    five_star_pity_map: dict[int, int] = {}
    for pool_stat in stats.pools.values():
        for pull in pool_stat.five_star_history:
            five_star_pity_map[pull.record_id] = pull.pulls_since_last_5star

    ordered = sorted(records, key=lambda r: (r.pulled_at, r.seq_in_batch, r.id))
    with dest.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(CSV_HEADERS)
        for rec in ordered:
            pool_name = config.rules.pools[rec.pool_type].display_name
            rate_up_str = (
                "" if rec.is_rate_up is None else ("是" if rec.is_rate_up else "否")
            )
            pity_str = str(five_star_pity_map.get(rec.id, ""))
            writer.writerow(
                [
                    rec.pulled_at,
                    rec.pool_type.value,
                    _neutralize_csv_cell(pool_name),
                    _neutralize_csv_cell(rec.banner_id or ""),
                    _neutralize_csv_cell(rec.item_name),
                    rec.item_type.value,
                    rec.rarity,
                    rate_up_str,
                    pity_str,
                    rec.seq_in_batch,
                    _neutralize_csv_cell(rec.remote_id or ""),
                ]
            )
    restrict_path_to_current_user(dest)
    return dest


def _parse_pool_type(raw_pool: str, config: ConfigBundle) -> PoolType:
    cleaned = raw_pool.strip()
    try:
        return PoolType(cleaned)
    except ValueError:
        pass
    for pt, rule in config.rules.pools.items():
        if rule.display_name == cleaned:
            return pt
    raise CollectorError(f"无法识别的卡池类型: {raw_pool!r}")


def _parse_bool_optional(raw: str | None) -> bool | None:
    if raw is None:
        return None
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    if cleaned in ("1", "true", "yes", "y", "是", "up"):
        return True
    if cleaned in ("0", "false", "no", "n", "否", "歪"):
        return False
    return None


def _parse_item_type(raw: str | None) -> ItemType:
    if not raw or not raw.strip():
        return ItemType.UNKNOWN
    cleaned = raw.strip().lower()
    mapping: dict[str, ItemType] = {
        "trekker": ItemType.TREKKER,
        "旅人": ItemType.TREKKER,
        "角色": ItemType.TREKKER,
        "disc": ItemType.DISC,
        "秘纹": ItemType.DISC,
        "装备": ItemType.DISC,
    }
    return mapping.get(cleaned, ItemType.UNKNOWN)


def import_csv(
    file_path: Path | str,
    config: ConfigBundle,
    *,
    max_file_bytes: int = MAX_IMPORT_FILE_BYTES,
    max_records: int = MAX_IMPORT_RECORDS,
) -> CollectedPayload:
    """从标准导出 CSV 或精简手填 CSV 导入抽卡记录（带体积与行数上限防护）。"""
    if is_unc_or_device_path(file_path):
        raise CollectorError("安全拦截：导入路径禁止使用 UNC 网络路径或设备路径。")
    src = Path(file_path)
    if src.is_symlink():
        raise CollectorError("安全拦截：禁止导入符号链接文件。")
    if not src.is_file():
        raise CollectorError(f"导入文件不存在: {src}")
    file_size = src.stat().st_size
    if file_size > max_file_bytes:
        raise CollectorError(
            f"CSV 文件体积过大（{file_size // (1024 * 1024)} MB），"
            f"超过安全上限 {max_file_bytes // (1024 * 1024)} MB。"
        )

    items: list[RawPullRecord] = []
    try:
        with src.open("r", encoding="utf-8-sig", newline="") as fp:
            reader = csv.DictReader(fp)
            if not reader.fieldnames:
                raise CollectorError("CSV 文件缺少表头行")
            for row_idx, row in enumerate(reader, start=2):
                if len(items) >= max_records:
                    raise CollectorError(
                        f"CSV 记录条数超过安全上限 {max_records:,} 条，已中止导入。"
                    )
                raw_pool = (row.get("pool_type") or row.get("pool_name") or "").strip()
                if not raw_pool:
                    raise CollectorError(f"第 {row_idx} 行缺少 pool_type/pool_name")
                pool_type = _parse_pool_type(raw_pool, config)

                pulled_at = (row.get("pulled_at") or "").strip()
                item_name = (row.get("item_name") or "").strip()
                rarity_raw = (row.get("rarity") or "").strip()
                if not pulled_at or not item_name or not rarity_raw:
                    raise CollectorError(
                        f"第 {row_idx} 行缺少必填字段（pulled_at/item_name/rarity）"
                    )

                seq_raw = (row.get("seq_in_batch") or "").strip()
                seq_val = int(seq_raw) if seq_raw else None
                banner_id = (row.get("banner_id") or "").strip() or None
                remote_id = (row.get("remote_id") or "").strip() or None

                items.append(
                    RawPullRecord(
                        remote_id=remote_id,
                        pool_type=pool_type,
                        banner_id=banner_id,
                        item_name=item_name,
                        item_type=_parse_item_type(row.get("item_type")),
                        rarity=int(rarity_raw),
                        is_rate_up=_parse_bool_optional(row.get("is_rate_up")),
                        pulled_at=pulled_at,
                        seq_in_batch=seq_val,
                    )
                )
    except CollectorError:
        raise
    except Exception as exc:
        raise CollectorError(f"CSV 文件解析失败: {exc}") from exc

    return CollectedPayload(
        source=RecordSource.IMPORT,
        masked_source_hint=src.name,
        items=items,
    )
