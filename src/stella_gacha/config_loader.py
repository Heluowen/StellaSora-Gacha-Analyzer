"""游戏配置加载器：支持默认配置校验、用户覆盖深度合并与词典/卡池查询。"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from stella_gacha.models.schema import (
    BannerConfig,
    BannersConfig,
    ItemConfig,
    ItemsConfig,
    PoolType,
    RulesConfig,
)
from stella_gacha.paths import AppPaths, get_app_paths, restrict_path_to_current_user

CONFIG_FILENAMES: dict[str, str] = {
    "rules": "rules.json",
    "banners": "banners.json",
    "items": "items.json",
}
MAX_CONFIG_FILE_BYTES = 16 * 1024 * 1024  # 16 MB 配置文件体积上限（防损坏/超大 JSON DoS）

_ITEM_PUNCT_TRANS = str.maketrans(
    {
        "（": "(",
        "）": ")",
        "，": ",",
        "！": "!",
        "～": "~",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "☆": "★",
        "：": ":",
    }
)


def normalize_item_query(text: str) -> str:
    """统一物品查询串的全半角标点、空白与大小写，避免全/半角混用导致漏匹配。"""
    translated = text.strip().translate(_ITEM_PUNCT_TRANS)
    return re.sub(r"\s+", "", translated).lower()


def deep_merge_dict(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """递归深度合并两个字典，override 中的非字典值覆盖 base。"""
    merged: dict[str, Any] = deepcopy(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = deep_merge_dict(existing, value)
        else:
            merged[key] = deepcopy(value)
    return merged


class ConfigBundle:
    """已通过严格校验的全套配置与高频索引查询助手。"""

    def __init__(
        self,
        *,
        rules: RulesConfig,
        banners: BannersConfig,
        items: ItemsConfig,
    ) -> None:
        self.rules = rules
        self.banners = banners
        self.items = items

        self._item_by_id: dict[str, ItemConfig] = {}
        self._item_by_name_lower: dict[str, ItemConfig] = {}
        self._item_by_norm: dict[str, ItemConfig] = {}
        for item in items.items:
            self._item_by_id[item.id.lower()] = item
            self._item_by_name_lower[item.name.strip().lower()] = item
            self._item_by_norm.setdefault(normalize_item_query(item.name), item)
            for alias in item.aliases:
                self._item_by_name_lower[alias.strip().lower()] = item
                self._item_by_norm.setdefault(normalize_item_query(alias), item)

        self._banner_by_id: dict[str, BannerConfig] = {
            b.banner_id: b for b in banners.banners
        }
        self._banners_by_pool: dict[PoolType, list[BannerConfig]] = {}
        for banner in banners.banners:
            self._banners_by_pool.setdefault(banner.pool_type, []).append(banner)
        for pool_banners in self._banners_by_pool.values():
            pool_banners.sort(key=lambda b: b.start_at)

    def find_item(self, query: str) -> ItemConfig | None:
        """按物品 ID、标准简体中文名或别名（忽略大小写与全半角标点差异）查询词典项。"""
        key = query.strip().lower()
        if not key:
            return None
        return (
            self._item_by_id.get(key)
            or self._item_by_name_lower.get(key)
            or self._item_by_norm.get(normalize_item_query(query))
        )

    def get_banner(self, banner_id: str) -> BannerConfig | None:
        """按 banner_id 查询卡池定义。"""
        return self._banner_by_id.get(banner_id)

    def is_limited_item(self, item_name: str) -> bool | None:
        """根据内置词典判断某物品是否为限定角色/秘纹（未收录返回 None）。"""
        matched = self.find_item(item_name)
        return matched.is_limited if matched is not None else None

    def _canonical_name(self, raw_name: str) -> str:
        matched = self.find_item(raw_name)
        return matched.name if matched is not None else raw_name.strip()

    def match_banner(
        self,
        pool_type: PoolType,
        pulled_at: str,
        *,
        item_name: str | None = None,
    ) -> BannerConfig | None:
        """根据卡池大类、时间戳及可选物品名（用于并发复刻卡池消歧）匹配所属期数卡池。"""
        candidates = [
            banner
            for banner in self._banners_by_pool.get(pool_type, [])
            if banner.start_at <= pulled_at <= banner.end_at
        ]
        if not candidates:
            return None
        if len(candidates) == 1 or not item_name:
            return candidates[0]

        canonical = self._canonical_name(item_name)
        for banner in candidates:
            up5 = {self._canonical_name(n) for n in banner.rate_up_5star}
            if canonical in up5:
                return banner
        for banner in candidates:
            up4 = {self._canonical_name(n) for n in banner.rate_up_4star}
            if canonical in up4:
                return banner
        return candidates[0]

    def resolve_is_rate_up(
        self,
        *,
        pool_type: PoolType,
        banner_id: str | None,
        item_name: str,
        rarity: int,
    ) -> bool | None:
        """判定某条抽卡记录是否命中当期 UP。

        规则：
        - 非限定池（`rate_up_share_5star is None`）返回 `None`；
        - 3★ 返回 `None`；
        - 若未匹配到具体 `banner_id`，返回 `None`；
        - 5★ 对照 `rate_up_5star`（兼容别名归并），4★ 在 `rate_up_4star` 非空时对照之。
        """
        pool_rule = self.rules.pools[pool_type]
        if pool_rule.rate_up_share_5star is None or rarity < 4 or not banner_id:
            return None

        banner = self._banner_by_id.get(banner_id)
        if banner is None:
            return None

        canonical_name = self._canonical_name(item_name)

        if rarity == 5:
            up5 = {self._canonical_name(n) for n in banner.rate_up_5star}
            return canonical_name in up5
        if rarity == 4 and banner.rate_up_4star:
            up4 = {self._canonical_name(n) for n in banner.rate_up_4star}
            return canonical_name in up4
        return None


class ConfigLoader:
    """负责从默认目录与用户覆盖目录加载、保存和重置 JSON 配置。"""

    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or get_app_paths()

    @staticmethod
    def _read_json(path: Path, *, max_bytes: int = MAX_CONFIG_FILE_BYTES) -> dict[str, Any]:
        if path.is_symlink():
            raise ValueError(f"安全拦截：禁止加载符号链接配置文件: {path}")
        size = path.stat().st_size
        if size > max_bytes:
            raise ValueError(f"配置文件体积超过安全上限（{max_bytes // (1024 * 1024)} MB）: {path}")
        with path.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
        if not isinstance(data, dict):
            raise ValueError(f"配置文件根节点必须为 JSON 对象: {path}")
        return data

    def _load_merged_raw(self, key: str) -> dict[str, Any]:
        filename = CONFIG_FILENAMES[key]
        base_path = self.paths.configs_dir / filename
        if not base_path.exists():
            raise FileNotFoundError(f"缺少默认配置文件: {base_path}")
        base_data = self._read_json(base_path)

        override_path = self.paths.config_overrides_dir / filename
        if override_path.exists():
            override_data = self._read_json(override_path)
            return deep_merge_dict(base_data, override_data)
        return base_data

    def load(self) -> ConfigBundle:
        """加载并严格校验全套配置文件。"""
        rules = RulesConfig.model_validate(self._load_merged_raw("rules"))
        banners = BannersConfig.model_validate(self._load_merged_raw("banners"))
        items = ItemsConfig.model_validate(self._load_merged_raw("items"))
        return ConfigBundle(
            rules=rules,
            banners=banners,
            items=items,
        )

    def load_override_raw(self, key: str) -> dict[str, Any]:
        """读取用户现有的覆盖配置文件字典（若不存在则返回空字典）。"""
        if key not in CONFIG_FILENAMES:
            raise KeyError(f"不支持的配置键: {key}")
        override_path = self.paths.config_overrides_dir / CONFIG_FILENAMES[key]
        if not override_path.exists():
            return {}
        return self._read_json(override_path)

    def save_override(self, key: str, override_data: dict[str, Any]) -> Path:
        """将用户自定义覆盖配置校验后写入 config_overrides 目录。"""
        if key not in CONFIG_FILENAMES:
            raise KeyError(f"不支持的配置键: {key}")

        # 先在内存中做合并与严格校验，防止写入损坏配置
        filename = CONFIG_FILENAMES[key]
        base_data = self._read_json(self.paths.configs_dir / filename)
        merged = deep_merge_dict(base_data, override_data)
        validators: dict[str, type[BaseModel]] = {
            "rules": RulesConfig,
            "banners": BannersConfig,
            "items": ItemsConfig,
        }
        validators[key].model_validate(merged)

        self.paths.ensure_user_dirs()
        target = self.paths.config_overrides_dir / filename
        with target.open("w", encoding="utf-8") as fp:
            json.dump(override_data, fp, ensure_ascii=False, indent=2)
        restrict_path_to_current_user(target)
        return target

    def reset_override(self, key: str) -> bool:
        """删除某项用户覆盖配置以恢复公测默认值。"""
        if key not in CONFIG_FILENAMES:
            raise KeyError(f"不支持的配置键: {key}")
        target = self.paths.config_overrides_dir / CONFIG_FILENAMES[key]
        if target.exists():
            target.unlink()
            return True
        return False
