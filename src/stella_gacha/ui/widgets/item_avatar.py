"""Qt 界面旅人/秘纹圆形头像 QPixmap / QIcon 渲染与缓存桥接。"""

from __future__ import annotations

from PySide6.QtGui import QIcon, QImage, QPixmap

from stella_gacha.analytics.item_icons import ItemIconRegistry, get_default_item_icon_registry
from stella_gacha.models.schema import ItemType

_PIXMAP_CACHE: dict[tuple[int, str, str, int, int, tuple[int, int, int, int], int], QPixmap] = {}


def clear_qt_avatar_cache() -> None:
    """清空 Qt 头像缓存（导入新图标包或重载配置时调用）。"""
    _PIXMAP_CACHE.clear()


def border_rgba_for_record(
    *,
    rarity: int,
    is_rate_up: bool | None = None,
    triggered_hard_pity: bool = False,
) -> tuple[int, int, int, int]:
    """按星级与 UP/歪 状态返回统一的圆形头像外环色。"""
    if triggered_hard_pity:
        return (248, 113, 113, 235)
    if rarity == 5:
        if is_rate_up is True:
            return (246, 200, 95, 240)
        if is_rate_up is False:
            return (248, 113, 113, 225)
        return (129, 140, 248, 220)
    if rarity == 4:
        return (167, 139, 250, 205)
    return (100, 116, 139, 175)


def get_item_avatar_pixmap(
    item_name: str,
    *,
    size: int = 32,
    item_type: ItemType | None = None,
    rarity: int = 5,
    is_rate_up: bool | None = None,
    triggered_hard_pity: bool = False,
    border_width: int = 2,
    registry: ItemIconRegistry | None = None,
) -> QPixmap:
    """返回可直接用于 QLabel 的高清圆形头像 QPixmap。"""
    reg = registry or get_default_item_icon_registry()
    border = border_rgba_for_record(
        rarity=rarity,
        is_rate_up=is_rate_up,
        triggered_hard_pity=triggered_hard_pity,
    )
    key = (
        id(reg),
        item_name.strip(),
        item_type.value if item_type is not None else "*",
        rarity,
        size,
        border,
        border_width,
    )
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    pil_img = reg.render_circular_avatar(
        item_name,
        size=size,
        item_type=item_type,
        rarity=rarity,
        border_rgba=border,
        border_width=border_width,
    ).convert("RGBA")
    raw = pil_img.tobytes("raw", "RGBA")
    qimg = QImage(
        raw,
        pil_img.width,
        pil_img.height,
        pil_img.width * 4,
        QImage.Format.Format_RGBA8888,
    ).copy()
    pixmap = QPixmap.fromImage(qimg)
    if len(_PIXMAP_CACHE) > 1024:
        _PIXMAP_CACHE.clear()
    _PIXMAP_CACHE[key] = pixmap
    return pixmap


def get_item_avatar_icon(
    item_name: str,
    *,
    size: int = 26,
    item_type: ItemType | None = None,
    rarity: int = 5,
    is_rate_up: bool | None = None,
    triggered_hard_pity: bool = False,
    registry: ItemIconRegistry | None = None,
) -> QIcon:
    """返回可直接用于 QTableWidgetItem.setIcon 的圆形头像 QIcon。"""
    return QIcon(
        get_item_avatar_pixmap(
            item_name,
            size=size,
            item_type=item_type,
            rarity=rarity,
            is_rate_up=is_rate_up,
            triggered_hard_pity=triggered_hard_pity,
            border_width=1 if size <= 24 else 2,
            registry=registry,
        )
    )
