"""高清星辉暗夜风 PNG 抽卡欧非战报长图渲染器（纯 Pillow + 2x 超采样抗锯齿 + 真实 Alpha 混合）。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from stella_gacha.analytics.luck_engine import LuckReport
from stella_gacha.analytics.stats import FiveStarPull
from stella_gacha.models.schema import Account, PoolType, Region

FontType = ImageFont.FreeTypeFont | ImageFont.ImageFont

# -----------------------------------------------------------------------------
# 色彩主题与视觉常量（星辉深空蓝紫 × 流光香槟金）
# -----------------------------------------------------------------------------
CANVAS_WIDTH = 1080
MARGIN_X = 40
CONTENT_WIDTH = CANVAS_WIDTH - MARGIN_X * 2  # 1000px
CARD_RADIUS = 22

COLOR_BG_TOP = (10, 13, 32)
COLOR_BG_MID = (20, 25, 58)
COLOR_BG_BOTTOM = (12, 16, 38)

COLOR_CARD_FILL = (21, 27, 58, 224)
COLOR_CARD_BORDER = (156, 176, 255, 68)
COLOR_CARD_HIGHLIGHT = (255, 255, 255, 48)

COLOR_TEXT_PRIMARY = (244, 247, 255, 255)
COLOR_TEXT_SECONDARY = (182, 194, 228, 255)
COLOR_TEXT_MUTED = (128, 142, 184, 255)
COLOR_GOLD = (246, 200, 95, 255)
COLOR_VIOLET = (167, 139, 250, 255)
COLOR_CYAN = (56, 189, 248, 255)
COLOR_EMERALD = (52, 211, 153, 255)
COLOR_AMBER = (251, 191, 36, 255)
COLOR_CRIMSON = (248, 113, 113, 255)

REGION_LABELS: dict[Region, str] = {
    Region.CN: "国服",
    Region.GLOBAL: "国际服",
    Region.JP: "日服",
}

POOL_SHORT_TAGS: dict[PoolType, tuple[str, tuple[int, int, int]]] = {
    PoolType.LIMITED_TREKKER: ("旅人限定", (167, 139, 250)),
    PoolType.LIMITED_DISC: ("秘纹限定", (244, 114, 182)),
    PoolType.STANDARD_TREKKER: ("常驻旅人", (96, 165, 250)),
    PoolType.STANDARD_DISC: ("常驻秘纹", (56, 189, 248)),
    PoolType.BEGINNER: ("新手启程", (52, 211, 153)),
}

# 中文行首避头标点集合（防止句号/逗号/右括号孤悬新行）
NO_START_CHARS = set("。，、；：！？）】》”’%.,;:!?)")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_./:%+-]+|.", re.DOTALL)


@dataclass(frozen=True, slots=True)
class GradeTheme:
    """按血统评级动态切换的主色调与辉光配置。"""

    primary: tuple[int, int, int]
    secondary: tuple[int, int, int]


GRADE_THEMES: dict[str, GradeTheme] = {
    "EX": GradeTheme((255, 212, 102), (244, 114, 182)),
    "S": GradeTheme((246, 200, 95), (245, 158, 11)),
    "A": GradeTheme((56, 189, 248), (129, 140, 248)),
    "B": GradeTheme((167, 139, 250), (99, 102, 241)),
    "C": GradeTheme((251, 146, 60), (245, 158, 11)),
    "D": GradeTheme((248, 113, 113), (239, 68, 68)),
    "-": GradeTheme((148, 163, 184), (100, 116, 139)),
}


class FontRegistry:
    """跨平台中文字体加载器（优先内置字体 -> Windows 微软雅黑/等线 -> 通用回退）。"""

    def __init__(self, custom_font_dir: Path | None = None) -> None:
        self._regular_path = self._find_font(
            custom_font_dir,
            candidates=[
                "NotoSansSC-Regular.otf",
                "SourceHanSansSC-Regular.otf",
                "msyh.ttc",
                "Deng.ttf",
                "simhei.ttf",
                "NotoSansCJK-Regular.ttc",
                "wqy-zenhei.ttc",
            ],
        )
        self._bold_path = (
            self._find_font(
                custom_font_dir,
                candidates=[
                    "NotoSansSC-Bold.otf",
                    "SourceHanSansSC-Bold.otf",
                    "msyhbd.ttc",
                    "Dengb.ttf",
                    "simhei.ttf",
                    "NotoSansCJK-Bold.ttc",
                ],
            )
            or self._regular_path
        )
        self._num_path = (
            self._find_font(
                custom_font_dir,
                candidates=[
                    "segoeuib.ttf",
                    "bahnschrift.ttf",
                    "arialbd.ttf",
                ],
            )
            or self._bold_path
        )
        self._cache: dict[tuple[str, int], FontType] = {}

    @staticmethod
    def _find_font(custom_dir: Path | None, candidates: list[str]) -> Path | None:
        search_dirs: list[Path] = []
        if custom_dir is not None:
            search_dirs.append(custom_dir)
        search_dirs.extend(
            [
                Path("C:/Windows/Fonts"),
                Path("/usr/share/fonts"),
                Path("/usr/share/fonts/opentype/noto"),
                Path("/usr/share/fonts/truetype/wqy"),
                Path("/System/Library/Fonts"),
            ]
        )
        for directory in search_dirs:
            if not directory.exists():
                continue
            for filename in candidates:
                candidate = directory / filename
                if candidate.exists():
                    return candidate
        return None

    def get(self, style: Literal["regular", "bold", "num"], size: int) -> FontType:
        key = (style, size)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        path = (
            self._bold_path
            if style == "bold"
            else (self._num_path if style == "num" else self._regular_path)
        )
        if path is not None:
            try:
                font: FontType = ImageFont.truetype(str(path), size=size)
                self._cache[key] = font
                return font
            except OSError:
                pass
        fallback = ImageFont.load_default()
        self._cache[key] = fallback
        return fallback


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: FontType) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _wrap_cjk_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: FontType,
    max_width: int,
) -> list[str]:
    """智能中英文混排折行：保留连续数字/英文词块完整，避免中文标点孤悬行首。"""
    if not text:
        return []
    tokens = TOKEN_PATTERN.findall(text)
    lines: list[str] = []
    current = ""

    for token in tokens:
        if token == "\n":
            lines.append(current.rstrip())
            current = ""
            continue
        candidate = current + token
        width, _ = _measure_text(draw, candidate, font)
        if width <= max_width or not current:
            current = candidate
        elif len(token) == 1 and token in NO_START_CHARS:
            # 避头标点贴附在当前行尾（少量超出不超过标点本身宽度）
            current = candidate
        else:
            lines.append(current.rstrip())
            current = token.lstrip() if token.strip() else ""

    if current:
        lines.append(current.rstrip())
    return lines


def _truncate_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: FontType,
    max_width: int,
) -> str:
    width, _ = _measure_text(draw, text, font)
    if width <= max_width:
        return text
    ellipsis = "…"
    out = text
    while out:
        out = out[:-1]
        w, _ = _measure_text(draw, out + ellipsis, font)
        if w <= max_width:
            return out + ellipsis
    return ellipsis


def _bar_gradient_for_pulls(
    pulls: int,
) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int, int]]:
    """按出金抽数返回 (渐变起点RGB, 渐变终点RGB, 文字高亮RGBA)。"""
    if pulls <= 30:
        return (16, 185, 129), (52, 211, 153), COLOR_EMERALD
    if pulls <= 60:
        return (14, 165, 233), (96, 165, 250), COLOR_CYAN
    if pulls <= 100:
        return (245, 158, 11), (252, 211, 77), COLOR_AMBER
    return (239, 68, 68), (244, 114, 182), COLOR_CRIMSON


def _draw_rounded_alpha_rect(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int,
    fill: tuple[int, int, int, int] | None = None,
    outline: tuple[int, int, int, int] | None = None,
    width: int = 1,
) -> None:
    """使用独立透明层 + alpha_composite 绘制真正半透明的圆角矩形。"""
    x1, y1, x2, y2 = box
    w, h = max(1, x2 - x1 + 1), max(1, y2 - y1 + 1)
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.rounded_rectangle(
        (0, 0, w - 1, h - 1),
        radius=radius,
        fill=fill,
        outline=outline,
        width=width,
    )
    canvas.alpha_composite(overlay, (x1, y1))


def _create_starlight_backdrop(
    width: int,
    height: int,
    theme: GradeTheme,
) -> Image.Image:
    """绘制深空蓝紫渐变 + 柔和星云极光辉光 + 微星尘背景。"""
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    top = np.array(COLOR_BG_TOP, dtype=np.float32)
    mid = np.array(COLOR_BG_MID, dtype=np.float32)
    bot = np.array(COLOR_BG_BOTTOM, dtype=np.float32)

    upper = np.clip(y / 0.45, 0.0, 1.0)
    lower = np.clip((y - 0.45) / 0.55, 0.0, 1.0)
    rgb = np.where(
        y <= 0.45,
        top * (1.0 - upper) + mid * upper,
        mid * (1.0 - lower) + bot * lower,
    )
    rgb_grid = np.broadcast_to(rgb[:, None, :], (height, width, 3)).astype(np.uint8)
    base = Image.fromarray(rgb_grid).convert("RGBA")

    # 柔和极光辉光层
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((width - 420, -140, width + 180, 420), fill=(*theme.primary, 66))
    gdraw.ellipse((-160, -80, 420, 440), fill=(109, 74, 255, 62))
    gdraw.ellipse(
        (-180, int(height * 0.42), 340, int(height * 0.42) + 460),
        fill=(56, 189, 248, 36),
    )
    gdraw.ellipse(
        (width - 360, height - 420, width + 140, height + 80),
        fill=(*theme.secondary, 44),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=96))
    base = Image.alpha_composite(base, glow)

    # 细腻微星尘与四角星芒点缀
    stars_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(stars_layer)
    rng = np.random.default_rng(778899)
    num_dots = max(65, height // 24)
    xs = rng.integers(24, width - 24, size=num_dots)
    ys = rng.integers(24, height - 24, size=num_dots)
    radii = rng.choice([1, 1, 1, 2], size=num_dots)
    alphas = rng.integers(38, 125, size=num_dots)
    for sx, sy, sr, sa in zip(xs, ys, radii, alphas, strict=True):
        sdraw.ellipse(
            (int(sx - sr), int(sy - sr), int(sx + sr), int(sy + sr)),
            fill=(224, 232, 255, int(sa)),
        )

    # 边角留白区精致星芒装饰（避开卡片文字区）
    sparkle_coords = [
        (width - 28, 122, 10, (*theme.primary, 175)),
        (66, 146, 9, (196, 181, 253, 130)),
        (width - 26, int(height * 0.48), 9, (125, 211, 252, 125)),
        (26, height - 86, 10, (*theme.primary, 140)),
    ]
    for cx, cy, sz, col in sparkle_coords:
        _draw_four_point_star(stars_layer, cx, cy, sz, col)

    # 海报外框细线与四角星金折角装饰
    sdraw.rounded_rectangle(
        (14, 14, width - 15, height - 15),
        radius=28,
        outline=(176, 196, 255, 36),
        width=1,
    )
    corner_len = 26
    corner_col = (*theme.primary, 165)
    right_edge = width - 15
    bot_edge = height - 15
    sdraw.line((14, 14, 14, 14 + corner_len), fill=corner_col, width=2)
    sdraw.line((14, 14, 14 + corner_len, 14), fill=corner_col, width=2)
    sdraw.line((right_edge - corner_len, 14, right_edge, 14), fill=corner_col, width=2)
    sdraw.line((right_edge, 14, right_edge, 14 + corner_len), fill=corner_col, width=2)
    sdraw.line((14, bot_edge - corner_len, 14, bot_edge), fill=corner_col, width=2)
    sdraw.line((14, bot_edge, 14 + corner_len, bot_edge), fill=corner_col, width=2)
    sdraw.line((right_edge - corner_len, bot_edge, right_edge, bot_edge), fill=corner_col, width=2)
    sdraw.line((right_edge, bot_edge - corner_len, right_edge, bot_edge), fill=corner_col, width=2)

    return Image.alpha_composite(base, stars_layer)


def _draw_four_point_star(
    canvas: Image.Image,
    cx: int,
    cy: int,
    size: int,
    color: tuple[int, int, int, int],
) -> None:
    """2x 超采样绘制锐利四角星芒矢量图标（绝不依赖字体字形）。"""
    scale = 2
    box = size * 2 + 6
    hi = Image.new("RGBA", (box * scale, box * scale), (0, 0, 0, 0))
    hdraw = ImageDraw.Draw(hi)
    mid = (box * scale) / 2.0
    outer = size * scale
    inner = max(2.0, outer * 0.25)
    pts = [
        (mid, mid - outer),
        (mid + inner, mid - inner),
        (mid + outer, mid),
        (mid + inner, mid + inner),
        (mid, mid + outer),
        (mid - inner, mid + inner),
        (mid - outer, mid),
        (mid - inner, mid - inner),
    ]
    hdraw.polygon(pts, fill=color)
    lo = hi.resize((box, box), Image.Resampling.LANCZOS)
    canvas.alpha_composite(lo, (cx - box // 2, cy - box // 2))


def _draw_section_heading(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    title: str,
    font: FontType,
    *,
    star_color: tuple[int, int, int, int],
    text_color: tuple[int, int, int, int] = COLOR_TEXT_PRIMARY,
) -> None:
    """绘制带矢量四角星芒图标的精致区块标题。"""
    _, th = _measure_text(draw, title, font)
    _draw_four_point_star(canvas, x + 9, y + th // 2 + 3, 9, star_color)
    draw.text((x + 26, y), title, font=font, fill=text_color)


def _draw_glass_card(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    radius: int = CARD_RADIUS,
    fill: tuple[int, int, int, int] = COLOR_CARD_FILL,
    border: tuple[int, int, int, int] = COLOR_CARD_BORDER,
    accent_tint: tuple[int, int, int] | None = None,
) -> None:
    """绘制带投影、半透明玻璃质感表面与顶部高光的精致卡片。"""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    pad = 16

    shadow = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        (pad, pad + 6, pad + w, pad + h + 6),
        radius=radius,
        fill=(4, 6, 18, 128),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=8))

    card = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    cdraw = ImageDraw.Draw(card)
    cdraw.rounded_rectangle(
        (pad, pad, pad + w, pad + h),
        radius=radius,
        fill=fill,
        outline=border,
        width=2,
    )

    if accent_tint is not None:
        wash = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        wdraw = ImageDraw.Draw(wash)
        wdraw.ellipse((-60, -80, int(w * 0.54), h + 40), fill=(*accent_tint, 38))
        wash = wash.filter(ImageFilter.GaussianBlur(radius=42))
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
        tinted = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
        tinted.paste(wash, (pad, pad), mask)
        card = Image.alpha_composite(card, tinted)
        cdraw = ImageDraw.Draw(card)
        cdraw.rounded_rectangle(
            (pad, pad, pad + w, pad + h),
            radius=radius,
            outline=(*accent_tint, 118),
            width=2,
        )

    cdraw.line(
        (pad + radius, pad + 2, pad + w - radius, pad + 2),
        fill=COLOR_CARD_HIGHLIGHT,
        width=1,
    )

    combined = Image.alpha_composite(shadow, card)
    canvas.alpha_composite(combined, (x1 - pad, y1 - pad))


def _draw_pill(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: FontType,
    *,
    bg: tuple[int, int, int, int],
    fg: tuple[int, int, int, int],
    outline: tuple[int, int, int, int] | None = None,
    pad_x: int = 12,
    pad_y: int = 5,
    min_width: int = 0,
) -> tuple[int, int]:
    """通过真实 Alpha 合成绘制通透发光的圆角胶囊标签，返回 (width, height)。"""
    tw, th = _measure_text(draw, text, font)
    pw = max(min_width, tw + pad_x * 2)
    ph = th + pad_y * 2 + 2
    _draw_rounded_alpha_rect(
        canvas,
        (x, y, x + pw, y + ph),
        radius=ph // 2,
        fill=bg,
        outline=outline,
        width=1 if outline else 0,
    )
    bbox = draw.textbbox((0, 0), text, font=font)
    tx = x + (pw - (bbox[2] - bbox[0])) // 2 - bbox[0]
    ty = y + (ph - (bbox[3] - bbox[1])) // 2 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=fg)
    return pw, ph


def _render_grade_crest(
    grade: str,
    theme: GradeTheme,
    fonts: FontRegistry,
    size: int = 164,
) -> Image.Image:
    """2x 超采样绘制星辉八边形血统评级徽章。"""
    scale = 2
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    cx = cy = s / 2.0

    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse((s * 0.14, s * 0.14, s * 0.86, s * 0.86), fill=(*theme.primary, 96))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=22))
    img = Image.alpha_composite(img, glow)

    draw = ImageDraw.Draw(img)

    def octagon(radius: float) -> list[tuple[float, float]]:
        pts: list[tuple[float, float]] = []
        for i in range(8):
            angle = math.radians(22.5 + i * 45.0)
            pts.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        return pts

    draw.polygon(
        octagon(s * 0.43), fill=(18, 23, 52, 242), outline=(*theme.primary, 228), width=5
    )
    draw.polygon(
        octagon(s * 0.365), fill=(26, 33, 72, 245), outline=(*theme.secondary, 165), width=3
    )

    for dy in (-s * 0.285, s * 0.285):
        draw.ellipse((cx - 5, cy + dy - 5, cx + 5, cy + dy + 5), fill=(*theme.primary, 230))

    grade_font_size = 96 if len(grade) <= 1 else 82
    gfont = fonts.get("num", grade_font_size)
    bbox = draw.textbbox((0, 0), grade, font=gfont)
    gw, gh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    gx = cx - gw / 2 - bbox[0]
    gy = cy - gh / 2 - bbox[1] - 10
    draw.text((gx, gy + 4), grade, font=gfont, fill=(0, 0, 0, 130))
    draw.text((gx, gy), grade, font=gfont, fill=(*theme.primary, 255))

    rfont = fonts.get("num", 20)
    rtext = "RANK"
    rb = draw.textbbox((0, 0), rtext, font=rfont)
    rx = cx - (rb[2] - rb[0]) / 2 - rb[0]
    ry = cy + s * 0.165 - rb[1]
    draw.text((rx, ry), rtext, font=rfont, fill=(210, 220, 255, 205))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def _render_radar_chart(
    report: LuckReport,
    theme: GradeTheme,
    fonts: FontRegistry,
    width: int = 454,
    height: int = 290,
) -> Image.Image:
    """2x 超采样绘制四维欧气雷达图，抗锯齿丝滑且标签零裁切。"""
    scale = 2
    sw, sh = width * scale, height * scale
    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    cx = sw / 2.0
    cy = sh / 2.0 + 4.0
    max_r = min(sw, sh) * 0.325

    dims = report.dimensions
    axes: list[tuple[str, float, float]] = [
        ("出金频率", dims.gold_frequency, -90.0),
        ("定向不歪", dims.rate_up_accuracy, 0.0),
        ("避保底力", dims.pity_avoidance, 90.0),
        ("紫光手气", dims.four_star_luck, 180.0),
    ]

    # 同心菱形刻度环（25 / 50 / 75 / 100）
    grid_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grid_layer)
    for frac in (0.25, 0.50, 0.75, 1.0):
        r = max_r * frac
        ring_pts = [
            (cx + r * math.cos(math.radians(deg)), cy + r * math.sin(math.radians(deg)))
            for _, _, deg in axes
        ]
        fill_col = (255, 255, 255, 12) if frac == 1.0 else None
        outline_col = (156, 178, 248, 92 if frac == 1.0 else 52)
        gdraw.polygon(ring_pts, fill=fill_col, outline=outline_col, width=2)

    for _, _, deg in axes:
        ex = cx + max_r * math.cos(math.radians(deg))
        ey = cy + max_r * math.sin(math.radians(deg))
        gdraw.line((cx, cy, ex, ey), fill=(156, 178, 248, 65), width=2)

    img = Image.alpha_composite(img, grid_layer)

    # 数据多边形
    data_pts: list[tuple[float, float]] = []
    for _, val, deg in axes:
        ratio = max(0.08, min(1.0, val / 100.0))
        r = max_r * ratio
        rad = math.radians(deg)
        data_pts.append((cx + r * math.cos(rad), cy + r * math.sin(rad)))

    poly_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(poly_layer)
    pdraw.polygon(data_pts, fill=(*theme.primary, 94))
    closed = [*data_pts, data_pts[0]]
    pdraw.line(closed, fill=(*theme.primary, 248), width=5, joint="curve")
    for px, py in data_pts:
        pdraw.ellipse((px - 12, py - 12, px + 12, py + 12), fill=(*theme.primary, 96))
        pdraw.ellipse((px - 6, py - 6, px + 6, py + 6), fill=(255, 255, 255, 255))
    pdraw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=(224, 232, 255, 175))
    img = Image.alpha_composite(img, poly_layer)

    draw = ImageDraw.Draw(img)
    # 50 分基准刻度微字
    tick_font = fonts.get("num", 16)
    draw.text((cx + 8, cy - max_r * 0.50 - 16), "50", font=tick_font, fill=(148, 168, 230, 150))

    # 四角中文维度标题 + 分数
    label_font = fonts.get("bold", 26)
    score_font = fonts.get("num", 26)
    for label, val, deg in axes:
        val_text = f"{val:.1f}"
        lb = draw.textbbox((0, 0), label, font=label_font)
        lw, lh = lb[2] - lb[0], lb[3] - lb[1]
        sb = draw.textbbox((0, 0), val_text, font=score_font)
        sw_t, sh_t = sb[2] - sb[0], sb[3] - sb[1]

        if deg == -90.0:  # 上
            lx = cx - lw / 2 - lb[0]
            ly = cy - max_r - lh - sh_t - 22 - lb[1]
            sx = cx - sw_t / 2 - sb[0]
            sy = cy - max_r - sh_t - 12 - sb[1]
        elif deg == 90.0:  # 下
            lx = cx - lw / 2 - lb[0]
            ly = cy + max_r + 14 - lb[1]
            sx = cx - sw_t / 2 - sb[0]
            sy = cy + max_r + lh + 24 - sb[1]
        elif deg == 0.0:  # 右
            lx = cx + max_r + 22 - lb[0]
            ly = cy - lh - 4 - lb[1]
            sx = cx + max_r + 22 - sb[0]
            sy = cy + 6 - sb[1]
        else:  # 左
            lx = cx - max_r - 22 - lw - lb[0]
            ly = cy - lh - 4 - lb[1]
            sx = cx - max_r - 22 - sw_t - sb[0]
            sy = cy + 6 - sb[1]

        draw.text((lx, ly), label, font=label_font, fill=COLOR_TEXT_PRIMARY)
        draw.text((sx, sy), val_text, font=score_font, fill=(*theme.primary, 255))

    return img.resize((width, height), Image.Resampling.LANCZOS)


def _draw_progress_bar(
    canvas: Image.Image,
    x: int,
    y: int,
    width: int,
    height: int,
    ratio: float,
    start_color: tuple[int, int, int],
    end_color: tuple[int, int, int],
) -> None:
    """绘制带真实渐变色与半透明轨道的圆角进度条。"""
    r = height // 2
    _draw_rounded_alpha_rect(
        canvas,
        (x, y, x + width, y + height),
        radius=r,
        fill=(12, 16, 38, 220),
        outline=(140, 160, 235, 58),
        width=1,
    )
    clamped = max(0.0, min(1.0, ratio))
    fill_w = round(width * clamped)
    if fill_w <= 0:
        return
    fill_w = max(fill_w, height)

    t = np.linspace(0.0, 1.0, fill_w, dtype=np.float32)[None, :, None]
    c0 = np.array(start_color, dtype=np.float32)[None, None, :]
    c1 = np.array(end_color, dtype=np.float32)[None, None, :]
    grad_rgb = (c0 * (1.0 - t) + c1 * t).astype(np.uint8)
    grad_rgb = np.broadcast_to(grad_rgb, (height, fill_w, 3))
    bar_img = Image.fromarray(grad_rgb).convert("RGBA")

    mask = Image.new("L", (fill_w, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, fill_w - 1, height - 1), radius=r, fill=255)
    bar_img.putalpha(mask)
    canvas.alpha_composite(bar_img, (x, y))


class ShareCardRenderer:
    """生成高清星辉暗夜风 PNG 抽卡欧非战报长图。"""

    def __init__(
        self,
        *,
        custom_font_dir: Path | None = None,
        max_five_star_rows: int = 16,
    ) -> None:
        self.fonts = FontRegistry(custom_font_dir)
        self.max_five_star_rows = max_five_star_rows

    def render(
        self,
        report: LuckReport,
        *,
        account: Account | None = None,
        generated_at: str | None = None,
        hide_uid: bool = False,
    ) -> Image.Image:
        """渲染战报为 RGBA Pillow Image 对象（支持 hide_uid 隐私打码模式）。"""
        theme = GRADE_THEMES.get(report.grade, GRADE_THEMES["-"])
        timestamp = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")

        all_five_stars: list[FiveStarPull] = []
        for pool_stat in report.stats.pools.values():
            all_five_stars.extend(pool_stat.five_star_history)
        all_five_stars.sort(key=lambda p: (p.pulled_at, p.pull_index), reverse=True)
        visible_five_stars = all_five_stars[: self.max_five_star_rows]
        hidden_count = max(0, len(all_five_stars) - len(visible_five_stars))

        # 预测量动态文本高度（保证绝不裁切或溢出）
        scratch = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        quote_font = self.fonts.get("regular", 18)
        body_font = self.fonts.get("regular", 17)

        summary_lines = _wrap_cjk_text(
            scratch, report.summary_comment, quote_font, CONTENT_WIDTH - 96
        )
        summary_h = max(1, len(summary_lines)) * 27 + 26

        col_text_w = (CONTENT_WIDTH - 24) // 2 - 74
        highlight_wrapped = [
            _wrap_cjk_text(scratch, item, body_font, col_text_w) for item in report.highlights
        ]
        advice_wrapped = [
            _wrap_cjk_text(scratch, item, body_font, col_text_w) for item in report.pity_advice
        ]

        def calc_bullet_height(blocks: list[list[str]]) -> int:
            return sum(len(lines) * 26 + 12 for lines in blocks) if blocks else 32

        diag_inner_h = max(
            calc_bullet_height(highlight_wrapped),
            calc_bullet_height(advice_wrapped),
        )

        header_h = 98
        hero_h = 208 + summary_h
        kpi_h = 124
        mid_row_h = 358
        seq_rows_h = max(1, len(visible_five_stars)) * 46 if visible_five_stars else 64
        seq_h = 84 + seq_rows_h + (36 if hidden_count > 0 else 10)
        diag_h = 74 + diag_inner_h + 16
        footer_h = 74

        gap = 24
        total_height = (
            32
            + header_h
            + 16
            + hero_h
            + gap
            + kpi_h
            + gap
            + mid_row_h
            + gap
            + seq_h
            + gap
            + diag_h
            + 20
            + footer_h
        )

        canvas = _create_starlight_backdrop(CANVAS_WIDTH, total_height, theme)
        draw = ImageDraw.Draw(canvas)

        y = 32
        self._draw_header(canvas, draw, y, theme, account, timestamp, hide_uid=hide_uid)
        y += header_h + 16

        self._draw_hero_card(canvas, draw, y, hero_h, report, theme, summary_lines)
        y += hero_h + gap

        self._draw_kpi_strip(canvas, draw, y, kpi_h, report, theme)
        y += kpi_h + gap

        self._draw_mid_analytics_row(canvas, draw, y, mid_row_h, report, theme)
        y += mid_row_h + gap

        self._draw_five_star_sequence(
            canvas, draw, y, seq_h, visible_five_stars, hidden_count, report, theme
        )
        y += seq_h + gap

        self._draw_diagnostics_row(
            canvas, draw, y, diag_h, highlight_wrapped, advice_wrapped, theme
        )
        y += diag_h + 20

        self._draw_footer(draw, y, report)
        return canvas

    @staticmethod
    def save_image(image: Image.Image, output_path: Path | str) -> Path:
        """将已渲染的 Pillow Image 保存为高清 PNG 文件（供预览弹窗复用避免重复渲染）。"""
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        image.convert("RGB").save(dest, format="PNG", optimize=True)
        return dest

    def render_to_file(
        self,
        report: LuckReport,
        output_path: Path | str,
        *,
        account: Account | None = None,
        generated_at: str | None = None,
        hide_uid: bool = False,
    ) -> Path:
        """渲染并保存为高清 PNG 文件。"""
        image = self.render(
            report,
            account=account,
            generated_at=generated_at,
            hide_uid=hide_uid,
        )
        return self.save_image(image, output_path)

    # -------------------------------------------------------------------------
    # 各区域精细绘制
    # -------------------------------------------------------------------------

    def _draw_header(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        theme: GradeTheme,
        account: Account | None,
        timestamp: str,
        *,
        hide_uid: bool = False,
    ) -> None:
        _draw_four_point_star(canvas, MARGIN_X + 24, y + 36, 22, (*theme.primary, 255))
        _draw_four_point_star(canvas, MARGIN_X + 44, y + 18, 9, (255, 255, 255, 220))

        title_font = self.fonts.get("bold", 34)
        sub_font = self.fonts.get("num", 14)
        draw.text(
            (MARGIN_X + 62, y + 10),
            "星塔旅人 · 抽卡欧非鉴定战报",
            font=title_font,
            fill=COLOR_TEXT_PRIMARY,
        )
        draw.text(
            (MARGIN_X + 64, y + 56),
            "STELLA SORA  ·  LOCAL GACHA LUCK REPORT",
            font=sub_font,
            fill=(*theme.primary, 225),
        )

        nickname = account.nickname if account is not None else "星塔旅人档案"
        if account is not None:
            uid_display = "UID 已隐藏" if hide_uid else f"UID {account.uid}"
            uid_label = f"{uid_display} · {REGION_LABELS[account.region]}"
        else:
            uid_label = "本地分析档案"
        name_font = self.fonts.get("bold", 19)
        meta_font = self.fonts.get("regular", 14)
        meta_raw = f"{uid_label}  |  {timestamp}"
        max_box_w = 400
        inner_max = max_box_w - 40
        nickname_clean = _truncate_text(draw, nickname, name_font, inner_max)
        meta_clean = _truncate_text(draw, meta_raw, meta_font, inner_max)
        nw, _ = _measure_text(draw, nickname_clean, name_font)
        mw, _ = _measure_text(draw, meta_clean, meta_font)
        box_w = min(max_box_w, max(260, max(nw, mw) + 40))
        box_x = CANVAS_WIDTH - MARGIN_X - box_w
        _draw_glass_card(
            canvas,
            (box_x, y + 8, CANVAS_WIDTH - MARGIN_X, y + 82),
            radius=16,
            fill=(24, 31, 66, 214),
        )
        draw.text((box_x + 20, y + 18), nickname_clean, font=name_font, fill=COLOR_TEXT_PRIMARY)
        draw.text(
            (box_x + 20, y + 48),
            meta_clean,
            font=meta_font,
            fill=COLOR_TEXT_SECONDARY,
        )

    def _draw_hero_card(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
        summary_lines: list[str],
    ) -> None:
        _draw_glass_card(
            canvas,
            (MARGIN_X, y, CANVAS_WIDTH - MARGIN_X, y + height),
            radius=24,
            accent_tint=theme.primary,
        )

        crest = _render_grade_crest(report.grade, theme, self.fonts, size=164)
        canvas.alpha_composite(crest, (MARGIN_X + 26, y + 22))

        mid_x = MARGIN_X + 214
        eyebrow_font = self.fonts.get("bold", 15)
        draw.text(
            (mid_x, y + 32),
            "星辉血统认证  ·  LUCK CERTIFICATE",
            font=eyebrow_font,
            fill=(*theme.primary, 235),
        )

        title_font = self.fonts.get("bold", 38)
        draw.text((mid_x, y + 58), report.title, font=title_font, fill=COLOR_TEXT_PRIMARY)

        pill_font = self.fonts.get("bold", 15)
        pw1, _ = _draw_pill(
            canvas,
            draw,
            mid_x,
            y + 116,
            f"超越全服 {report.beat_percent:.1f}% 理论玩家",
            pill_font,
            bg=(*theme.primary, 42),
            fg=(*theme.primary, 255),
            outline=(*theme.primary, 150),
            pad_x=15,
            pad_y=7,
        )
        _draw_pill(
            canvas,
            draw,
            mid_x + pw1 + 12,
            y + 116,
            report.confidence_level,
            self.fonts.get("regular", 15),
            bg=(148, 163, 210, 36),
            fg=COLOR_TEXT_SECONDARY,
            outline=(148, 163, 210, 96),
            pad_x=14,
            pad_y=7,
        )

        # 右侧超大综合得分
        score_str = f"{report.composite_score:.1f}"
        score_font = self.fonts.get("num", 68)
        unit_font = self.fonts.get("num", 20)
        sub_font = self.fonts.get("regular", 14)

        sw, _ = _measure_text(draw, score_str, score_font)
        uw, _ = _measure_text(draw, "/ 100", unit_font)
        right_edge = CANVAS_WIDTH - MARGIN_X - 32
        sx = right_edge - sw - uw - 8
        draw.text((sx, y + 38), score_str, font=score_font, fill=(*theme.primary, 255))
        draw.text((right_edge - uw, y + 82), "/ 100", font=unit_font, fill=COLOR_TEXT_MUTED)

        raw_note = f"原始分位 {report.raw_score:.1f}  ·  {report.simulations:,} 次模拟"
        rw, _ = _measure_text(draw, raw_note, sub_font)
        draw.text((right_edge - rw, y + 126), raw_note, font=sub_font, fill=COLOR_TEXT_SECONDARY)

        # 底部点评引用条（真实 Alpha 混合）
        quote_y = y + 196
        quote_h = height - 216
        qx1, qx2 = MARGIN_X + 26, CANVAS_WIDTH - MARGIN_X - 26
        _draw_rounded_alpha_rect(
            canvas,
            (qx1, quote_y, qx2, quote_y + quote_h),
            radius=14,
            fill=(11, 15, 36, 175),
            outline=(148, 168, 240, 48),
            width=1,
        )
        draw.rounded_rectangle(
            (qx1 + 12, quote_y + 12, qx1 + 17, quote_y + quote_h - 12),
            radius=3,
            fill=(*theme.primary, 235),
        )
        qfont = self.fonts.get("regular", 18)
        ty = quote_y + 13
        for line in summary_lines:
            draw.text((qx1 + 30, ty), line, font=qfont, fill=COLOR_TEXT_PRIMARY)
            ty += 27

    def _draw_kpi_strip(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        stats = report.stats
        gap = 18
        card_w = (CONTENT_WIDTH - gap * 3) // 4

        avg_str = (
            f"{stats.overall_avg_pulls_per_5star:.1f} 抽"
            if stats.overall_avg_pulls_per_5star is not None
            else "--"
        )
        win_str = (
            f"{stats.limited_win_rate * 100:.1f}%"
            if stats.limited_win_rate is not None
            else "--"
        )
        kpis: list[tuple[str, str, str, tuple[int, int, int]]] = [
            (
                "总招募次数",
                f"{stats.total_pulls:,}",
                f"约 {stats.estimated_currency:,} {stats.currency_name}",
                (167, 139, 250),
            ),
            (
                "五星总数",
                f"{stats.total_5star} 个",
                f"综合出率 {stats.overall_5star_rate * 100:.2f}%",
                theme.primary,
            ),
            (
                "平均出金间隔",
                avg_str,
                f"理论期望 {report.expected_5star_pulls:.1f} 抽",
                (56, 189, 248),
            ),
            (
                "限定不歪率",
                win_str,
                f"UP {stats.limited_rate_up_5star} · 歪池 {stats.limited_off_banner_5star}",
                (52, 211, 153),
            ),
        ]

        label_font = self.fonts.get("regular", 15)
        val_font = self.fonts.get("bold", 30)
        sub_font = self.fonts.get("regular", 14)

        for idx, (label, value, sub, accent) in enumerate(kpis):
            cx1 = MARGIN_X + idx * (card_w + gap)
            cx2 = cx1 + card_w
            _draw_glass_card(canvas, (cx1, y, cx2, y + height), radius=18)
            draw.rounded_rectangle(
                (cx1 + 20, y + 12, cx1 + 64, y + 16),
                radius=2,
                fill=(*accent, 235),
            )
            draw.text((cx1 + 20, y + 24), label, font=label_font, fill=COLOR_TEXT_SECONDARY)
            draw.text((cx1 + 20, y + 50), value, font=val_font, fill=COLOR_TEXT_PRIMARY)
            draw.text((cx1 + 20, y + 92), sub, font=sub_font, fill=COLOR_TEXT_MUTED)

    def _draw_mid_analytics_row(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        gap = 20
        col_w = (CONTENT_WIDTH - gap) // 2
        sec_font = self.fonts.get("bold", 20)

        # 左卡：四维雷达图
        lx1, lx2 = MARGIN_X, MARGIN_X + col_w
        _draw_glass_card(canvas, (lx1, y, lx2, y + height), radius=22)
        _draw_section_heading(
            canvas,
            draw,
            lx1 + 24,
            y + 20,
            "四维血统雷达",
            sec_font,
            star_color=(*theme.primary, 245),
        )
        radar = _render_radar_chart(report, theme, self.fonts, width=col_w - 32, height=height - 64)
        canvas.alpha_composite(radar, (lx1 + 16, y + 54))

        # 右卡：双轨保底与卡池追踪
        rx1, rx2 = lx2 + gap, CANVAS_WIDTH - MARGIN_X
        _draw_glass_card(canvas, (rx1, y, rx2, y + height), radius=22)
        _draw_section_heading(
            canvas, draw, rx1 + 24, y + 20, "双轨保底与卡池追踪", sec_font, star_color=COLOR_CYAN
        )

        trekker = report.stats.pools[PoolType.LIMITED_TREKKER]
        disc = report.stats.pools[PoolType.LIMITED_DISC]
        spark = trekker.active_spark

        spark_pulls = spark.pulls_in_banner if spark is not None else 0
        spark_limit = spark.spark_threshold if spark is not None else 120
        spark_sub = (
            f"{spark.banner_name} · 已达井可直领！"
            if (spark is not None and spark.spark_reached)
            else (
                f"{spark.banner_name} · 差 {spark.remaining_to_spark} 抽"
                if spark is not None
                else "当前暂无活跃限时旅人卡池"
            )
        )

        tracks = [
            (
                "旅人限时 · 160 共享硬保底",
                f"{trekker.current_hard_pity} / {trekker.hard_pity_limit}",
                f"累计 {trekker.total_pulls} 抽 · 距保底还差 {trekker.remaining_to_hard_pity} 抽",
                trekker.current_hard_pity / float(trekker.hard_pity_limit),
                (139, 92, 246),
                (246, 200, 95),
            ),
            (
                "当期旅人 · 120 单池直领井",
                f"{spark_pulls} / {spark_limit}",
                spark_sub,
                spark_pulls / float(spark_limit),
                (56, 189, 248),
                (129, 140, 248),
            ),
            (
                "秘纹限时 · 120 限时硬保底",
                f"{disc.current_hard_pity} / {disc.hard_pity_limit}",
                f"累计 {disc.total_pulls} 抽 · 距保底还差 {disc.remaining_to_hard_pity} 抽",
                disc.current_hard_pity / float(disc.hard_pity_limit),
                (244, 114, 182),
                (251, 191, 36),
            ),
        ]

        t_font = self.fonts.get("bold", 16)
        n_font = self.fonts.get("num", 16)
        s_font = self.fonts.get("regular", 13)
        bar_w = col_w - 48
        cy = y + 68
        for title, count_txt, sub_txt, ratio, c0, c1 in tracks:
            draw.text((rx1 + 24, cy), title, font=t_font, fill=COLOR_TEXT_PRIMARY)
            cw, _ = _measure_text(draw, count_txt, n_font)
            draw.text((rx2 - 24 - cw, cy), count_txt, font=n_font, fill=COLOR_GOLD)
            _draw_progress_bar(canvas, rx1 + 24, cy + 28, bar_w, 14, ratio, c0, c1)
            sub_clean = _truncate_text(draw, sub_txt, s_font, bar_w)
            draw.text((rx1 + 24, cy + 48), sub_clean, font=s_font, fill=COLOR_TEXT_MUTED)
            cy += 80

        std_t = report.stats.pools[PoolType.STANDARD_TREKKER]
        std_d = report.stats.pools[PoolType.STANDARD_DISC]
        beg = report.stats.pools[PoolType.BEGINNER]
        summary_strip = (
            f"常驻旅人 {std_t.total_pulls} 抽({std_t.five_star_count}金)  ·  "
            f"常驻秘纹 {std_d.total_pulls} 抽({std_d.five_star_count}金)  ·  "
            f"新手池 {beg.total_pulls} 抽({beg.five_star_count}金)"
        )
        _draw_rounded_alpha_rect(
            canvas,
            (rx1 + 24, y + height - 46, rx2 - 24, y + height - 16),
            radius=10,
            fill=(12, 16, 38, 180),
            outline=(140, 160, 235, 36),
            width=1,
        )
        draw.text(
            (rx1 + 36, y + height - 39),
            _truncate_text(draw, summary_strip, s_font, bar_w - 24),
            font=s_font,
            fill=COLOR_TEXT_SECONDARY,
        )

    def _draw_five_star_sequence(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        visible: list[FiveStarPull],
        hidden_count: int,
        report: LuckReport,
        theme: GradeTheme,
    ) -> None:
        _draw_glass_card(canvas, (MARGIN_X, y, CANVAS_WIDTH - MARGIN_X, y + height), radius=22)

        sec_font = self.fonts.get("bold", 20)
        legend_font = self.fonts.get("regular", 13)
        _draw_section_heading(
            canvas,
            draw,
            MARGIN_X + 24,
            y + 20,
            "五星出金记录轨迹（最新在前）",
            sec_font,
            star_color=(*theme.primary, 245),
        )

        legends = [
            ("≤30 欧", COLOR_EMERALD),
            ("31~60 稳", COLOR_CYAN),
            ("61~100 偏非", COLOR_AMBER),
            (">100 保底警告", COLOR_CRIMSON),
        ]
        lx = CANVAS_WIDTH - MARGIN_X - 24
        for label, col in reversed(legends):
            lw, _ = _measure_text(draw, label, legend_font)
            lx -= lw
            draw.text((lx, y + 25), label, font=legend_font, fill=COLOR_TEXT_SECONDARY)
            lx -= 16
            draw.ellipse((lx, y + 28, lx + 10, y + 38), fill=col)
            lx -= 16

        if not visible:
            empty_font = self.fonts.get("regular", 17)
            draw.text(
                (MARGIN_X + 28, y + 74),
                "当前暂无五星出货记录，继续攒运等待金色星辉闪耀吧！",
                font=empty_font,
                fill=COLOR_TEXT_MUTED,
            )
            return

        tag_font = self.fonts.get("bold", 13)
        name_font = self.fonts.get("bold", 16)
        pull_num_font = self.fonts.get("bold", 15)
        date_font = self.fonts.get("num", 14)

        row_y = y + 66
        bar_x = MARGIN_X + 344
        bar_max_w = 434

        for idx, item in enumerate(visible):
            row_alpha = 150 if idx % 2 == 0 else 108
            _draw_rounded_alpha_rect(
                canvas,
                (MARGIN_X + 20, row_y, CANVAS_WIDTH - MARGIN_X - 20, row_y + 38),
                radius=10,
                fill=(14, 19, 44, row_alpha),
            )

            # 卡池短标签（半透明发光胶囊）
            pool_txt, pool_rgb = POOL_SHORT_TAGS[item.pool_type]
            _draw_pill(
                canvas,
                draw,
                MARGIN_X + 30,
                row_y + 7,
                pool_txt,
                tag_font,
                bg=(*pool_rgb, 36),
                fg=(*pool_rgb, 255),
                outline=(*pool_rgb, 110),
                pad_x=10,
                pad_y=3,
                min_width=76,
            )

            # 角色/秘纹名称
            item_name = _truncate_text(draw, item.item_name, name_font, 134)
            draw.text(
                (MARGIN_X + 118, row_y + 8),
                item_name,
                font=name_font,
                fill=COLOR_TEXT_PRIMARY,
            )

            # UP / 歪 / 硬保底 / 常规 徽标
            if item.triggered_hard_pity:
                _draw_pill(
                    canvas,
                    draw,
                    MARGIN_X + 264,
                    row_y + 7,
                    "硬保底",
                    tag_font,
                    bg=(248, 113, 113, 44),
                    fg=COLOR_CRIMSON,
                    outline=(248, 113, 113, 150),
                    pad_x=9,
                    pad_y=3,
                    min_width=58,
                )
            elif item.is_rate_up is True:
                _draw_pill(
                    canvas,
                    draw,
                    MARGIN_X + 264,
                    row_y + 7,
                    "UP",
                    tag_font,
                    bg=(246, 200, 95, 42),
                    fg=COLOR_GOLD,
                    outline=(246, 200, 95, 155),
                    pad_x=12,
                    pad_y=3,
                    min_width=58,
                )
            elif item.is_rate_up is False:
                _draw_pill(
                    canvas,
                    draw,
                    MARGIN_X + 264,
                    row_y + 7,
                    "歪",
                    tag_font,
                    bg=(248, 113, 113, 40),
                    fg=COLOR_CRIMSON,
                    outline=(248, 113, 113, 135),
                    pad_x=12,
                    pad_y=3,
                    min_width=58,
                )
            else:
                _draw_pill(
                    canvas,
                    draw,
                    MARGIN_X + 264,
                    row_y + 7,
                    "常规",
                    tag_font,
                    bg=(148, 163, 184, 34),
                    fg=COLOR_TEXT_SECONDARY,
                    outline=(148, 163, 184, 95),
                    pad_x=10,
                    pad_y=3,
                    min_width=58,
                )

            # 横向双色渐变进度条
            pool_limit = report.stats.pools[item.pool_type].hard_pity_limit
            scale_base = max(pool_limit, item.pulls_since_last_5star, 120)
            ratio = item.pulls_since_last_5star / float(scale_base)
            c0, c1, txt_col = _bar_gradient_for_pulls(item.pulls_since_last_5star)
            _draw_progress_bar(
                canvas,
                bar_x,
                row_y + 12,
                bar_max_w,
                14,
                max(ratio, 22.0 / bar_max_w),
                c0,
                c1,
            )

            # 抽数文字（使用中文字体避免 "抽" 缺字）
            pull_txt = f"{item.pulls_since_last_5star} 抽"
            draw.text(
                (bar_x + bar_max_w + 14, row_y + 9),
                pull_txt,
                font=pull_num_font,
                fill=txt_col,
            )

            # 日期
            date_short = item.pulled_at[:10]
            dw, _ = _measure_text(draw, date_short, date_font)
            draw.text(
                (CANVAS_WIDTH - MARGIN_X - 32 - dw, row_y + 10),
                date_short,
                font=date_font,
                fill=COLOR_TEXT_MUTED,
            )
            row_y += 46

        if hidden_count > 0:
            more_txt = f"… 其余 {hidden_count} 条更早五星记录已省略，可在桌面客户端查看完整时间轴"
            draw.text(
                (MARGIN_X + 28, row_y + 4),
                more_txt,
                font=self.fonts.get("regular", 14),
                fill=COLOR_TEXT_MUTED,
            )

    def _draw_diagnostics_row(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        y: int,
        height: int,
        highlight_blocks: list[list[str]],
        advice_blocks: list[list[str]],
        theme: GradeTheme,
    ) -> None:
        gap = 20
        col_w = (CONTENT_WIDTH - gap) // 2
        sec_font = self.fonts.get("bold", 19)
        body_font = self.fonts.get("regular", 17)

        # 左栏：欧非高光
        lx1, lx2 = MARGIN_X, MARGIN_X + col_w
        _draw_glass_card(canvas, (lx1, y, lx2, y + height), radius=22)
        _draw_section_heading(
            canvas,
            draw,
            lx1 + 24,
            y + 20,
            "高光与扎心时刻",
            sec_font,
            star_color=COLOR_GOLD,
            text_color=COLOR_GOLD,
        )
        cy = y + 60
        for lines in highlight_blocks:
            draw.polygon(
                [(lx1 + 31, cy + 7), (lx1 + 36, cy + 12), (lx1 + 31, cy + 17), (lx1 + 26, cy + 12)],
                fill=(*theme.primary, 235),
            )
            for line in lines:
                draw.text((lx1 + 48, cy), line, font=body_font, fill=COLOR_TEXT_PRIMARY)
                cy += 26
            cy += 12

        # 右栏：下池保底规划
        rx1, rx2 = lx2 + gap, CANVAS_WIDTH - MARGIN_X
        _draw_glass_card(canvas, (rx1, y, rx2, y + height), radius=22)
        _draw_section_heading(
            canvas,
            draw,
            rx1 + 24,
            y + 20,
            "双轨保底与下池建议",
            sec_font,
            star_color=COLOR_CYAN,
            text_color=COLOR_CYAN,
        )
        cy = y + 60
        for lines in advice_blocks:
            draw.polygon(
                [(rx1 + 31, cy + 7), (rx1 + 36, cy + 12), (rx1 + 31, cy + 17), (rx1 + 26, cy + 12)],
                fill=COLOR_CYAN,
            )
            for line in lines:
                draw.text((rx1 + 48, cy), line, font=body_font, fill=COLOR_TEXT_PRIMARY)
                cy += 26
            cy += 12

    def _draw_footer(
        self,
        draw: ImageDraw.ImageDraw,
        y: int,
        report: LuckReport,
    ) -> None:
        draw.line(
            (MARGIN_X, y, CANVAS_WIDTH - MARGIN_X, y),
            fill=(148, 168, 240, 58),
            width=1,
        )
        f_font = self.fonts.get("regular", 14)
        left_txt = (
            "Generated locally by StellaSora Gacha Analyzer  ·  纯本地离线计算  ·  MIT Open Source"
        )
        right_txt = f"规则基准: 5★ 2.0% · 160共享保底 + 120单池井 · 共 {report.total_pulls} 抽"
        draw.text((MARGIN_X, y + 18), left_txt, font=f_font, fill=COLOR_TEXT_MUTED)
        rw, _ = _measure_text(draw, right_txt, f_font)
        draw.text(
            (CANVAS_WIDTH - MARGIN_X - rw, y + 18),
            right_txt,
            font=f_font,
            fill=COLOR_TEXT_MUTED,
        )
