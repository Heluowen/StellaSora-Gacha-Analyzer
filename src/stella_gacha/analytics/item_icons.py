"""旅人与秘纹图标映射引擎（名称/别名归一化匹配、2x 抗锯齿圆形头像渲染与安全本地缓存）。"""

from __future__ import annotations

import contextlib
import io
import re
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from stella_gacha.config_loader import ConfigBundle, ConfigLoader
from stella_gacha.models.schema import ItemConfig, ItemType
from stella_gacha.paths import (
    AppPaths,
    get_app_paths,
    is_unc_or_device_path,
    restrict_path_to_current_user,
)

ICON_EXTENSIONS: tuple[str, ...] = (".png", ".webp", ".jpg", ".jpeg")
MAX_ITEM_ICON_BYTES = 2 * 1024 * 1024
MAX_ITEM_ICON_DIM = 1024
MAX_ICON_PACK_FILES = 500
MAX_ICON_PACK_ZIP_BYTES = 64 * 1024 * 1024

_FALLBACK_BG_BY_RARITY: dict[int, tuple[tuple[int, int, int], tuple[int, int, int]]] = {
    5: ((54, 42, 92), (246, 200, 95)),
    4: ((46, 36, 86), (167, 139, 250)),
    3: ((30, 42, 72), (125, 211, 252)),
}

_DEFAULT_REGISTRY: ItemIconRegistry | None = None
_DEFAULT_REGISTRY_KEY: tuple[str, str, int] | None = None


def normalize_item_lookup_key(name: str) -> str:
    """将角色/秘纹名归一化（统一全半角括号、去除空白与大小写差异）。"""
    text = name.strip().replace("（", "(").replace("）", ")")
    return re.sub(r"\s+", "", text).lower()


def _safe_filename_stem(raw: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", raw.strip())
    return cleaned.strip(" .")


def _is_safe_icon_file(path: Path, allowed_root: Path) -> bool:
    raw = str(path)
    if not raw or is_unc_or_device_path(raw):
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
        resolved = path.resolve()
        root_resolved = allowed_root.resolve()
        if not resolved.is_relative_to(root_resolved):
            return False
        size = resolved.stat().st_size
        return 0 < size <= MAX_ITEM_ICON_BYTES
    except OSError:
        return False


def _load_fallback_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        Path("C:/Windows/Fonts/msyhbd.ttc"),
        Path("C:/Windows/Fonts/Dengb.ttf"),
        Path("C:/Windows/Fonts/simhei.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ):
        if cand.exists():
            with contextlib.suppress(OSError):
                return ImageFont.truetype(str(cand), size=size)
    return ImageFont.load_default()


class ItemIconRegistry:
    """将抽卡记录中的旅人/秘纹名称映射到高清圆形图标，并带安全兜底与内存缓存。"""

    def __init__(
        self,
        *,
        items: list[ItemConfig] | None = None,
        bundled_dir: Path | None = None,
        user_dir: Path | None = None,
    ) -> None:
        paths = get_app_paths()
        self.bundled_dir = bundled_dir if bundled_dir is not None else paths.bundled_icons_dir
        self.user_dir = user_dir if user_dir is not None else paths.user_icons_dir

        self._by_typed_key: dict[tuple[ItemType, str], ItemConfig] = {}
        self._by_key: dict[str, ItemConfig] = {}
        self._raw_cache: dict[str, Image.Image | None] = {}
        self._avatar_cache: dict[
            tuple[str, str, int, int, tuple[int, int, int, int], int], Image.Image
        ] = {}

        if items is not None:
            self.update_catalog(items)

    def update_catalog(self, items: list[ItemConfig]) -> None:
        self._by_typed_key.clear()
        self._by_key.clear()
        for meta in items:
            keys = [normalize_item_lookup_key(meta.name)]
            keys.extend(normalize_item_lookup_key(al) for al in meta.aliases)
            keys.append(normalize_item_lookup_key(meta.id))
            for k in keys:
                if not k:
                    continue
                self._by_typed_key.setdefault((meta.item_type, k), meta)
                self._by_key.setdefault(k, meta)
        self.clear_cache()

    def clear_cache(self) -> None:
        self._raw_cache.clear()
        self._avatar_cache.clear()

    def resolve_item_meta(
        self, item_name: str, item_type: ItemType | None = None
    ) -> ItemConfig | None:
        key = normalize_item_lookup_key(item_name)
        if not key:
            return None
        if item_type is not None and item_type != ItemType.UNKNOWN:
            hit = self._by_typed_key.get((item_type, key))
            if hit is not None:
                return hit
        return self._by_key.get(key)

    def resolve_icon_path(
        self, item_name: str, item_type: ItemType | None = None
    ) -> Path | None:
        """按「用户覆盖目录 > 内置图标目录」定位最匹配的图标文件。"""
        meta = self.resolve_item_meta(item_name, item_type)
        stems: list[str] = []
        if meta is not None:
            stems.append(meta.id)
            safe_canon = _safe_filename_stem(meta.name)
            if safe_canon:
                stems.append(safe_canon)
        safe_raw = _safe_filename_stem(item_name)
        if safe_raw and safe_raw not in stems:
            stems.append(safe_raw)

        for root in (self.user_dir, self.bundled_dir):
            if not root.exists() or root.is_symlink():
                continue
            for stem in stems:
                for ext in ICON_EXTENSIONS:
                    cand = root / f"{stem}{ext}"
                    if _is_safe_icon_file(cand, root):
                        return cand
        return None

    def load_raw_icon(
        self, item_name: str, item_type: ItemType | None = None
    ) -> Image.Image | None:
        norm = normalize_item_lookup_key(item_name)
        cache_key = f"{item_type.value if item_type else '*'}::{norm}"
        if cache_key in self._raw_cache:
            cached = self._raw_cache[cache_key]
            return cached.copy() if cached is not None else None

        path = self.resolve_icon_path(item_name, item_type)
        loaded: Image.Image | None = None
        if path is not None:
            with contextlib.suppress(Exception), Image.open(path) as img:
                if (
                    16 <= img.width <= MAX_ITEM_ICON_DIM
                    and 16 <= img.height <= MAX_ITEM_ICON_DIM
                ):
                    loaded = img.convert("RGBA")

        self._raw_cache[cache_key] = loaded
        return loaded.copy() if loaded is not None else None

    def render_circular_avatar(
        self,
        item_name: str,
        *,
        size: int,
        item_type: ItemType | None = None,
        rarity: int = 5,
        border_rgba: tuple[int, int, int, int] = (246, 200, 95, 220),
        border_width: int = 2,
    ) -> Image.Image:
        """2x 超采样绘制抗锯齿圆形头像（缺图时自动渲染星辉首字圆形兜底徽标）。"""
        size = max(16, int(size))
        bw = max(0, int(border_width))
        norm = normalize_item_lookup_key(item_name)
        tkey = item_type.value if item_type is not None else "*"
        ckey = (norm, tkey, rarity, size, border_rgba, bw)
        cached = self._avatar_cache.get(ckey)
        if cached is not None:
            return cached.copy()

        scale = 2
        s = size * scale
        pad = bw * scale
        inner_size = max(8, s - pad * 2)

        raw = self.load_raw_icon(item_name, item_type)
        canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))

        if raw is not None:
            side = min(raw.width, raw.height)
            left = (raw.width - side) // 2
            top = (raw.height - side) // 2
            cropped = raw.crop((left, top, left + side, top + side)).resize(
                (inner_size, inner_size), Image.Resampling.LANCZOS
            )
            mask = Image.new("L", (inner_size, inner_size), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, inner_size - 1, inner_size - 1), fill=255)
            circle_img = Image.new("RGBA", (inner_size, inner_size), (0, 0, 0, 0))
            circle_img.paste(cropped, (0, 0), mask)
            canvas.alpha_composite(circle_img, (pad, pad))
        else:
            bg_rgb, fg_rgb = _FALLBACK_BG_BY_RARITY.get(rarity, ((36, 44, 72), (186, 200, 236)))
            draw = ImageDraw.Draw(canvas)
            draw.ellipse((pad, pad, s - pad - 1, s - pad - 1), fill=(*bg_rgb, 245))
            glyph = item_name.strip()[:1] or "★"
            font = _load_fallback_font(max(12, int(inner_size * 0.48)))
            bbox = draw.textbbox((0, 0), glyph, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = (s - tw) / 2.0 - bbox[0]
            ty = (s - th) / 2.0 - bbox[1]
            draw.text((tx, ty), glyph, font=font, fill=(*fg_rgb, 255))

        if bw > 0:
            ring = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            rdraw = ImageDraw.Draw(ring)
            inset = max(1, (bw * scale) // 2)
            rdraw.ellipse(
                (inset, inset, s - inset - 1, s - inset - 1),
                outline=border_rgba,
                width=bw * scale,
            )
            canvas = Image.alpha_composite(canvas, ring)

        result = canvas.resize((size, size), Image.Resampling.LANCZOS)
        if len(self._avatar_cache) > 1024:
            self._avatar_cache.clear()
        self._avatar_cache[ckey] = result
        return result.copy()


def import_icon_pack_zip(zip_path: Path | str, dest_dir: Path) -> int:
    """安全解压并导入用户图标包 (.zip) 到用户覆盖目录（防 Zip-Slip 与解压炸弹）。"""
    src = Path(zip_path)
    if is_unc_or_device_path(str(src)) or is_unc_or_device_path(str(dest_dir)):
        raise ValueError("不支持网络 UNC 路径")
    if src.is_symlink() or not src.is_file():
        raise ValueError("图标包文件不存在或无效")
    if src.stat().st_size > MAX_ICON_PACK_ZIP_BYTES:
        raise ValueError("图标包体积超过 64 MB 安全上限")

    dest_dir.mkdir(parents=True, exist_ok=True)
    restrict_path_to_current_user(dest_dir)
    dest_resolved = dest_dir.resolve()

    imported = 0
    with zipfile.ZipFile(src, "r") as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        if len(infos) > MAX_ICON_PACK_FILES:
            raise ValueError(f"图标包内文件数超过 {MAX_ICON_PACK_FILES} 个安全上限")

        for info in infos:
            raw_parts = re.split(r"[/\\]+", info.filename)
            if any(p == ".." for p in raw_parts) or info.filename.startswith(("/", "\\")):
                continue
            member_name = Path(info.filename).name
            suffix = Path(member_name).suffix.lower()
            stem = _safe_filename_stem(Path(member_name).stem)
            if not stem or suffix not in ICON_EXTENSIONS:
                continue
            if info.file_size <= 0 or info.file_size > MAX_ITEM_ICON_BYTES:
                continue
            raw = zf.read(info)
            if len(raw) > MAX_ITEM_ICON_BYTES:
                continue
            try:
                with Image.open(io.BytesIO(raw)) as img:
                    if not (
                        16 <= img.width <= MAX_ITEM_ICON_DIM
                        and 16 <= img.height <= MAX_ITEM_ICON_DIM
                    ):
                        continue
                    rgba = img.convert("RGBA")
                    side = min(rgba.width, rgba.height)
                    left = (rgba.width - side) // 2
                    top = (rgba.height - side) // 2
                    clean = rgba.crop((left, top, left + side, top + side)).resize(
                        (128, 128), Image.Resampling.LANCZOS
                    )
            except Exception:
                continue

            target = (dest_resolved / f"{stem}.png").resolve()
            if not target.is_relative_to(dest_resolved) or target.is_symlink():
                continue
            clean.save(target, format="PNG", optimize=True)
            imported += 1

    if _DEFAULT_REGISTRY is not None:
        _DEFAULT_REGISTRY.clear_cache()
    return imported


def reset_default_item_icon_registry() -> None:
    """重置进程级共享图标注册表缓存。"""
    global _DEFAULT_REGISTRY, _DEFAULT_REGISTRY_KEY
    _DEFAULT_REGISTRY = None
    _DEFAULT_REGISTRY_KEY = None


def get_default_item_icon_registry(
    *,
    config: ConfigBundle | None = None,
    paths: AppPaths | None = None,
    force_refresh: bool = False,
) -> ItemIconRegistry:
    """获取进程级共享的默认图标注册表（无参命中缓存为 O(1) 零磁盘 IO）。"""
    global _DEFAULT_REGISTRY, _DEFAULT_REGISTRY_KEY

    if not force_refresh and config is None and paths is None and _DEFAULT_REGISTRY is not None:
        return _DEFAULT_REGISTRY

    resolved_paths = paths or get_app_paths()
    items_list: list[ItemConfig]
    if config is not None:
        items_list = list(config.items.items)
    else:
        items_list = []
        with contextlib.suppress(Exception):
            items_list = list(ConfigLoader(resolved_paths).load().items.items)

    key = (
        str(resolved_paths.bundled_icons_dir),
        str(resolved_paths.user_icons_dir),
        len(items_list),
    )
    if force_refresh or _DEFAULT_REGISTRY is None or key != _DEFAULT_REGISTRY_KEY:
        _DEFAULT_REGISTRY = ItemIconRegistry(
            items=items_list,
            bundled_dir=resolved_paths.bundled_icons_dir,
            user_dir=resolved_paths.user_icons_dir,
        )
        _DEFAULT_REGISTRY_KEY = key
    return _DEFAULT_REGISTRY
