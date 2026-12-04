"""《星塔旅人》本地离线画面 OCR 采集器（单页识别、自动翻页连扫与本地截图批量导入）。

特性：
- 纯本地离线 RapidOCR（PaddleOCR v4 ONNX），不读游戏内存、不注入进程、零反作弊风险；
- 表格表头自适应标定（分辨率与宽高比无关），自动翻页第 2 页起仅裁剪表体提速；
- 图形星级宽度 + 5★ 暖色底纹 + 红色 UP 角标三路视觉判定；
- 词典精确归一化 + 低置信度安全模糊纠错，不误改新版本未收录角色/秘纹；
- 分钟级同批定序与历史重叠锚点增量早停，以及取消/Esc/移鼠/失焦四重安全保护。
"""

from __future__ import annotations

import difflib
import math
import re
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image, UnidentifiedImageError

from stella_gacha.collectors.base import (
    BaseCollector,
    CollectedPayload,
    CollectorError,
    ProgressCallback,
    RawPullRecord,
    SyncCancelledError,
    SyncProgress,
)
from stella_gacha.collectors.window_capture import (
    Win32WindowController,
    WindowController,
)
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import (
    TIMESTAMP_FORMAT,
    ItemType,
    PoolType,
    RecordSource,
    Region,
)
from stella_gacha.paths import is_unc_or_device_path

# =============================================================================
# 常量与正则
# =============================================================================

_UID_RE = re.compile(r"UID\s*[:：]?\s*(\d{5,20})", re.IGNORECASE)
_PAGE_RE = re.compile(r"^\s*(\d{1,4})\s*/\s*(\d{1,4})\s*$")
_TIMESTAMP_RE = re.compile(
    r"(20\d{2})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})"
    r"[日\s]*(\d{1,2})\s*[:：]\s*(\d{2})(?:\s*[:：]\s*(\d{2}))?"
)
_CLEAN_NAME_EDGE_RE = re.compile(r"^[\s·•\-_—:：,，.。/\\|]+|[\s·•\-_—:：,，.。/\\|]+$")
_DECOR_STRIP_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_PURE_STAR_NOISE_RE = re.compile(r"^[★☆*·•\s]+$")
_OCR_PUNCT_TRANS = str.maketrans(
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
        "*": "★",
        "：": ":",
    }
)
_TS_OCR_TRANS = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "；": ":"})

# RapidOCR (PP-OCRv4) 实测 OOV 缺字与高频视觉形近字等价组（仅用于词典候选比对，绝不改写未知新角色）
_OCR_CONFUSABLE_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"嘭", "膨", "彭", "砰"}),  # OOV: ★~嘭嘭少女~★
    frozenset({"菈", "拉", "苔", "落", "莅", "苙"}),  # OOV: 菈露 / 圣夜菈露
    frozenset({"冀", "翼"}),  # 14px 实测: 希冀 -> 希翼
    frozenset({"霭", "露", "霞"}),  # 实测: 朝霭 -> 朝露
    frozenset({"潋", "激", "敛"}),  # 14px 实测: 潋滟故池水 -> 激滟/敛滟
    frozenset({"帷", "惟", "维"}),  # 14px 实测: 罗帷春染岁朝新 -> 罗惟
    frozenset({"芮", "瑞", "茵"}),  # 格芮
    frozenset({"槿", "瑾", "谨"}),  # 紫槿
    frozenset({"铃", "玲"}),  # 花铃
    frozenset({"灭", "火"}),  # 黯灭
    frozenset({"水", "木"}),  # 潋滟故池水
)
_CHAR_TO_CANON_CONFUSABLE: dict[str, str] = {}
for _grp in _OCR_CONFUSABLE_GROUPS:
    _rep = min(_grp)
    for _ch in _grp:
        _CHAR_TO_CANON_CONFUSABLE[_ch] = _rep

# 表头列名容错词表
_HEADER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "type": ("类型", "類型", "类别", "type"),
    "rarity": ("品级", "品級", "星级", "稀有度", "rarity"),
    "name": ("名字", "名称", "名稱", "物品", "name"),
    "banner": ("卡池名称", "卡池名稱", "卡池", "banner"),
    "time": ("时间", "時間", "获取时间", "time"),
}

# 国服实测 5 列中心相对 (col_time_x - col_type_x) 的标准归一化比例
_CANONICAL_COL_RATIOS: dict[str, float] = {
    "type": 0.0,
    "rarity": 0.1552,
    "name": 0.3583,
    "banner": 0.6643,
    "time": 1.0,
}

_MOUSE_FAILSAFE_DISTANCE_PX = 120.0
MAX_SCREENSHOT_FILES = 300
MAX_SCREENSHOT_BYTES = 32 * 1024 * 1024  # 单张截图 32 MB 上限
MAX_SCREENSHOT_PIXELS = 36_000_000  # 36M 像素上限（覆盖 8K 截图，防解压炸弹 OOM）


# =============================================================================
# 数据结构与 OCR 引擎抽象
# =============================================================================


@dataclass(frozen=True, slots=True)
class OcrBox:
    """单条 OCR 识别文本框及其像素边界。"""

    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    score: float

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) * 0.5

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) * 0.5

    @property
    def width(self) -> float:
        return max(1.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)


class OcrBackend(Protocol):
    """本地 OCR 后端协议（便于单元测试注入模拟识别结果）。"""

    def recognize(self, image_rgb: np.ndarray) -> list[OcrBox]: ...


class RapidOcrBackend:
    """基于 rapidocr-onnxruntime 的纯离线懒加载 OCR 后端。"""

    _shared_engine: Any | None = None

    def __init__(self, *, intra_op_num_threads: int = 4) -> None:
        self._threads = max(1, intra_op_num_threads)

    def _get_engine(self) -> Any:
        if RapidOcrBackend._shared_engine is not None:
            return RapidOcrBackend._shared_engine
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise CollectorError(
                "未安装离线 OCR 依赖 rapidocr-onnxruntime，"
                '请执行 `pip install -e ".[ocr]"` 后重试。'
            ) from exc
        try:
            engine = RapidOCR(use_cls=False, intra_op_num_threads=self._threads)
        except Exception:
            engine = RapidOCR(use_cls=False)
        RapidOcrBackend._shared_engine = engine
        return engine

    def recognize(self, image_rgb: np.ndarray) -> list[OcrBox]:
        engine = self._get_engine()
        result, _ = engine(image_rgb)
        boxes: list[OcrBox] = []
        for entry in result or ():
            pts, text, score = entry
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            boxes.append(
                OcrBox(
                    x0=min(xs),
                    y0=min(ys),
                    x1=max(xs),
                    y1=max(ys),
                    text=str(text).strip(),
                    score=float(score),
                )
            )
        return boxes


@dataclass(frozen=True, slots=True)
class TableGeometry:
    """经表头锚点标定后的招募记录表格几何参数（分辨率无关）。"""

    width: int
    height: int
    header_y: float
    header_bottom: float
    col_type_x: float
    col_rarity_x: float
    col_name_x: float
    col_banner_x: float
    col_time_x: float
    table_span_x: float
    modal_left: int
    modal_right: int
    pag_top: int
    pag_bottom: int
    pag_x0: int = 0
    pag_x1: int = 0
    prev_btn_norm: tuple[float, float] | None = None
    next_btn_norm: tuple[float, float] | None = None
    detected_pool_type: PoolType | None = None
    detected_uid: str | None = None


@dataclass(frozen=True, slots=True)
class ParsedGachaRow:
    """单行招募记录的 OCR + 视觉融合解析结果。"""

    item_type: ItemType
    rarity: int
    item_name: str
    raw_item_name: str
    name_score: float
    banner_name: str | None
    pulled_at: str
    has_up_badge: bool
    corrected_by_dict: bool = False


@dataclass(frozen=True, slots=True)
class ParsedGachaPage:
    """单页招募记录解析结果。"""

    rows: list[ParsedGachaRow]  # 自上而下（最新在前）
    pool_type: PoolType | None
    current_page: int | None
    total_pages: int | None
    uid: str | None
    geometry: TableGeometry

    @property
    def signature(self) -> tuple[tuple[str, int, str], ...]:
        return tuple((r.pulled_at, r.rarity, r.item_name) for r in self.rows)


# 供增量重叠比对使用的既有数据库摘要条目：(pulled_at, item_name, rarity, seq_in_batch)
ExistingRecordBrief = tuple[str, str, int, int]


# =============================================================================
# 文本解析、词典纠错与视觉判星
# =============================================================================


def mask_uid_for_log(uid: str | None) -> str:
    """在实时日志中对 UID 做脱敏展示。"""
    if not uid:
        return "未识别"
    cleaned = uid.strip()
    if len(cleaned) <= 4:
        return "***"
    return f"{cleaned[:2]}***{cleaned[-3:]}"


def map_pool_title_to_type(title: str) -> PoolType | None:
    """将游戏招募记录下拉框标题映射为标准 PoolType。"""
    cleaned = re.sub(r"\s+", "", title).lower()
    if not cleaned:
        return None
    if any(kw in cleaned for kw in ("新手", "启程", "初心", "beginner", "novice")):
        return PoolType.BEGINNER

    is_trekker = any(kw in cleaned for kw in ("旅人", "角色", "trekker", "character"))
    is_disc = any(kw in cleaned for kw in ("秘纹", "秘紋", "武器", "disc", "weapon"))
    is_limited = any(
        kw in cleaned for kw in ("限时", "限時", "限定", "特选", "精选", "up", "limited")
    )
    is_standard = any(
        kw in cleaned for kw in ("常驻", "常駐", "普通", "标准", "standard", "permanent")
    )

    if is_trekker and is_limited:
        return PoolType.LIMITED_TREKKER
    if is_disc and is_limited:
        return PoolType.LIMITED_DISC
    if is_trekker and is_standard:
        return PoolType.STANDARD_TREKKER
    if is_disc and is_standard:
        return PoolType.STANDARD_DISC
    return None


def parse_ocr_item_type(text: str) -> ItemType:
    """解析类型列文字（旅人 / 秘纹）。"""
    cleaned = re.sub(r"\s+", "", text).lower()
    if any(kw in cleaned for kw in ("旅人", "角色", "trekker")):
        return ItemType.TREKKER
    if any(kw in cleaned for kw in ("秘纹", "秘紋", "disc")):
        return ItemType.DISC
    return ItemType.UNKNOWN


def parse_ocr_timestamp(text: str) -> str | None:
    """解析游戏招募历史时间（兼容无空格 `2026/11/2804:28`、O/l 数字误识与带秒格式）。"""
    normalized = text.translate(_TS_OCR_TRANS)
    match = _TIMESTAMP_RE.search(normalized)
    if match is None:
        return None
    year, month, day, hour, minute = (int(match.group(i)) for i in range(1, 6))
    second = int(match.group(6)) if match.group(6) is not None else 0
    try:
        dt = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    return dt.strftime(TIMESTAMP_FORMAT)


def _norm_ocr_name(text: str) -> str:
    return re.sub(r"\s+", "", text.strip().translate(_OCR_PUNCT_TRANS)).lower()


def _extract_core_text(text: str) -> str:
    return _DECOR_STRIP_RE.sub("", text).lower()


def _collapse_repeats(text: str) -> str:
    if len(text) <= 1:
        return text
    out: list[str] = [text[0]]
    for ch in text[1:]:
        if ch != out[-1]:
            out.append(ch)
    return "".join(out)


def _to_confusable_skeleton(text: str) -> str:
    return "".join(_CHAR_TO_CANON_CONFUSABLE.get(ch, ch) for ch in text)


def _candidate_similarity(raw_norm: str, raw_core: str, cand_text: str) -> float:
    """融合完整归一串、去装饰符号核心词干、形近等价骨架与 CTC 叠字折叠的综合相似度。"""
    cand_norm = _norm_ocr_name(cand_text)
    sim_full = difflib.SequenceMatcher(None, raw_norm, cand_norm).ratio()
    best = sim_full

    cand_core = _extract_core_text(cand_text)
    if len(raw_core) >= 2 and len(cand_core) >= 2:
        sim_core = difflib.SequenceMatcher(None, raw_core, cand_core).ratio()
        best = max(best, sim_core)

        # 视觉形近等价组比对（仅在字符长度相近时启用，防止短串误拉高）
        raw_sk = _to_confusable_skeleton(raw_core)
        cand_sk = _to_confusable_skeleton(cand_core)
        if abs(len(raw_sk) - len(cand_sk)) <= 1:
            sim_sk = difflib.SequenceMatcher(None, raw_sk, cand_sk).ratio()
            best = max(best, sim_sk * 0.96)

        # CTC 叠字吞并补偿（仅当词典候选本身含连续叠字如「嘭嘭」「转转」时生效）
        cand_dedup = _collapse_repeats(cand_sk)
        if len(cand_dedup) < len(cand_sk):
            raw_dedup = _collapse_repeats(raw_sk)
            if len(raw_dedup) >= 3 and raw_dedup == cand_dedup:
                best = max(best, 0.95)
            elif len(raw_dedup) >= 3:
                sim_dedup = difflib.SequenceMatcher(None, raw_dedup, cand_dedup).ratio()
                best = max(best, sim_dedup * 0.90)

    return best


def fuzzy_correct_item_name(
    raw_name: str,
    *,
    item_type: ItemType,
    rarity: int,
    score: float,
    config: ConfigBundle,
) -> tuple[str, bool]:
    """利用内置词典做多视角安全归一与形近/OOV/叠字纠错，绝不误改未收录新角色/秘纹。"""
    cleaned = _CLEAN_NAME_EDGE_RE.sub("", raw_name.strip())
    if not cleaned:
        return raw_name.strip(), False

    exact = config.find_item(cleaned)
    if exact is not None:
        return exact.name, (exact.name != cleaned)

    candidates = [
        item
        for item in config.items.items
        if item.rarity == rarity
        and (item_type == ItemType.UNKNOWN or item.item_type == item_type)
    ]
    if not candidates:
        return cleaned, False

    raw_norm = _norm_ocr_name(cleaned)
    raw_core = _extract_core_text(cleaned)

    # 1. 去装饰符号后的核心词干精确唯一命中（如「清扫时间DAYO」->「清扫时间DA♥YO」）
    if len(raw_core) >= 2:
        core_hits = [
            c.name
            for c in candidates
            if _extract_core_text(c.name) == raw_core
            or any(_extract_core_text(a) == raw_core for a in c.aliases)
        ]
        if len(core_hits) == 1:
            return core_hits[0], True

        # 2. 视觉形近等价组 + 叠字折叠唯一命中（如 希翼->希冀、膨少女->★~嘭嘭少女~★）
        raw_sk = _to_confusable_skeleton(raw_core)
        raw_sk_dedup = _collapse_repeats(raw_sk)
        sk_hits: list[str] = []
        for c in candidates:
            forms = [c.name, *c.aliases]
            matched_form = False
            for form in forms:
                fc = _extract_core_text(form)
                fsk = _to_confusable_skeleton(fc)
                if fsk == raw_sk and len(fc) == len(raw_core):
                    matched_form = True
                    break
                fsk_dedup = _collapse_repeats(fsk)
                if (
                    len(fsk_dedup) < len(fsk)
                    and len(raw_sk_dedup) >= 3
                    and fsk_dedup == raw_sk_dedup
                ):
                    matched_form = True
                    break
            if matched_form:
                sk_hits.append(c.name)
        if len(sk_hits) == 1:
            return sk_hits[0], True

    # 3. 1 字残缺抢救（如生僻字丢字「朝」->「朝霭」）：仅在同星级同类别下存在唯一首字匹配时补全
    if len(cleaned) == 1:
        prefix_matches = [c.name for c in candidates if c.name.startswith(cleaned)]
        if len(prefix_matches) == 1:
            return prefix_matches[0], True
        return cleaned, False

    scored: list[tuple[float, str]] = []
    for cand in candidates:
        best_ratio = _candidate_similarity(raw_norm, raw_core, cand.name)
        for alias in cand.aliases:
            best_ratio = max(best_ratio, _candidate_similarity(raw_norm, raw_core, alias))
        scored.append((best_ratio, cand.name))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_ratio, top_name = scored[0]
    second_ratio = scored[1][0] if len(scored) > 1 else 0.0

    if len(raw_core) >= 3 and top_ratio >= 0.72 and (top_ratio - second_ratio) >= 0.08:
        return top_name, True

    top_core = _extract_core_text(top_name)
    if (
        len(raw_core) == 2
        and score < 0.78
        and top_ratio >= 0.50
        and second_ratio < top_ratio
        and len(top_core) == 2
        and (raw_core[0] == top_core[0] or raw_core[1] == top_core[1])
    ):
        return top_name, True

    return cleaned, False


def _match_header_key(text: str) -> str | None:
    cleaned = re.sub(r"\s+", "", text).lower()
    if not cleaned or len(cleaned) > 10:
        return None
    for key, keywords in _HEADER_KEYWORDS.items():
        if any(cleaned == kw or kw in cleaned for kw in keywords):
            return key
    return None


def _locate_pagination_buttons(
    img_rgb: np.ndarray,
    pag_box: OcrBox,
    table_span_x: float,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """根据页码框（如 1/121）精确定位左右 `<` / `>` 翻页圆形按钮的归一化中心坐标。"""
    h, w, _ = img_rgb.shape
    pcx, pcy = pag_box.cx, pag_box.cy

    def _find_circle(x_min_f: float, x_max_f: float, fallback_dx: float) -> tuple[float, float]:
        x0 = max(0, round(x_min_f))
        x1 = min(w, round(x_max_f))
        y0 = max(0, round(pcy - 0.042 * table_span_x))
        y1 = min(h, round(pcy + 0.042 * table_span_x))
        if x1 > x0 + 4 and y1 > y0 + 4:
            patch = img_rgb[y0:y1, x0:x1]
            dark = (patch[:, :, 0] < 115) & (patch[:, :, 1] < 130) & (patch[:, :, 2] < 170)
            pts = np.argwhere(dark)
            if len(pts) >= 15:
                cx = (x0 + float(pts[:, 1].mean())) / float(w)
                cy = (y0 + float(pts[:, 0].mean())) / float(h)
                return (cx, cy)
        return (
            max(0.02, min(0.98, (pcx + fallback_dx) / float(w))),
            max(0.02, min(0.98, pcy / float(h))),
        )

    prev_btn = _find_circle(
        pcx - 0.145 * table_span_x,
        pcx - 0.050 * table_span_x,
        -0.095 * table_span_x,
    )
    next_btn = _find_circle(
        pcx + 0.050 * table_span_x,
        pcx + 0.145 * table_span_x,
        +0.092 * table_span_x,
    )
    return prev_btn, next_btn


def calibrate_table_geometry(
    img_rgb: np.ndarray,
    boxes: Sequence[OcrBox],
) -> tuple[TableGeometry, tuple[int, int] | None]:
    """从整图 OCR 结果中标定表头 5 列坐标、卡池名称、UID 与分页按钮位置。"""
    h, w, _ = img_rgb.shape

    detected_uid: str | None = None
    for box in boxes:
        if box.cy >= 0.85 * h and box.cx <= 0.40 * w:
            m = _UID_RE.search(box.text)
            if m is not None:
                detected_uid = m.group(1)
                break

    header_candidates: list[tuple[str, OcrBox]] = []
    for box in boxes:
        key = _match_header_key(box.text)
        if key is not None and 0.15 * h <= box.cy <= 0.55 * h:
            header_candidates.append((key, box))

    best_cluster: dict[str, OcrBox] = {}
    for _, anchor in header_candidates:
        cluster: dict[str, OcrBox] = {}
        for key, cand in header_candidates:
            if abs(cand.cy - anchor.cy) <= 0.032 * h and (
                key not in cluster or cand.score > cluster[key].score
            ):
                cluster[key] = cand
        if len(cluster) > len(best_cluster):
            best_cluster = cluster

    if len(best_cluster) < 3:
        raise CollectorError(
            "未在画面中识别到《星塔旅人》「招募记录」表头（类型 / 品级 / 名字 / 卡池名称 / 时间）。"
            "请确认游戏已打开招募记录弹窗且未被其他窗口遮挡。"
        )

    header_y = float(np.median([b.cy for b in best_cluster.values()]))
    header_bottom = float(max(b.y1 for b in best_cluster.values()))

    known_keys = [k for k in ("type", "rarity", "name", "banner", "time") if k in best_cluster]
    left_key, right_key = known_keys[0], known_keys[-1]
    ratio_delta = _CANONICAL_COL_RATIOS[right_key] - _CANONICAL_COL_RATIOS[left_key]
    if ratio_delta <= 0.05:
        raise CollectorError("招募记录表头列宽标定异常，请确保完整露出招募记录窗口。")

    table_span_x = (best_cluster[right_key].cx - best_cluster[left_key].cx) / ratio_delta
    if table_span_x < 0.25 * w:
        raise CollectorError("招募记录窗口过小或被裁剪，无法准确标定列宽。")

    base_type_x = best_cluster[left_key].cx - _CANONICAL_COL_RATIOS[left_key] * table_span_x

    def _col_x(key: str) -> float:
        if key in best_cluster:
            return best_cluster[key].cx
        return base_type_x + _CANONICAL_COL_RATIOS[key] * table_span_x

    col_type_x = _col_x("type")
    col_rarity_x = _col_x("rarity")
    col_name_x = _col_x("name")
    col_banner_x = _col_x("banner")
    col_time_x = _col_x("time")

    detected_pool: PoolType | None = None
    for box in boxes:
        if (header_y - 0.18 * h) <= box.cy <= (header_y - 0.04 * h):
            mapped = map_pool_title_to_type(box.text)
            if mapped is not None:
                detected_pool = mapped
                break

    page_info: tuple[int, int] | None = None
    pag_box: OcrBox | None = None
    for box in boxes:
        if box.cy > header_bottom + 0.30 * h:
            pm = _PAGE_RE.match(box.text)
            if pm is not None:
                cur_p, tot_p = int(pm.group(1)), int(pm.group(2))
                if 1 <= cur_p <= max(1, tot_p):
                    page_info = (cur_p, tot_p)
                    pag_box = box
                    break

    prev_btn: tuple[float, float] | None = None
    next_btn: tuple[float, float] | None = None
    if pag_box is not None:
        prev_btn, next_btn = _locate_pagination_buttons(img_rgb, pag_box, table_span_x)
        pag_top = int(max(0.0, pag_box.y0 - 0.025 * h))
        pag_bottom = int(min(float(h), pag_box.y1 + 0.030 * h))
        pag_x0 = int(max(0.0, pag_box.x0 - 0.015 * table_span_x))
        pag_x1 = int(min(float(w), pag_box.x1 + 0.015 * table_span_x))
    else:
        pag_top = int(min(float(h), header_bottom + 0.40 * h))
        pag_bottom = int(min(float(h), header_bottom + 0.50 * h))
        pag_x0 = int(max(0.0, col_name_x + 0.10 * table_span_x))
        pag_x1 = int(min(float(w), col_banner_x - 0.05 * table_span_x))

    modal_left = int(max(0.0, col_type_x - 0.115 * table_span_x))
    modal_right = int(min(float(w), col_time_x + 0.155 * table_span_x))

    geometry = TableGeometry(
        width=w,
        height=h,
        header_y=header_y,
        header_bottom=header_bottom,
        col_type_x=col_type_x,
        col_rarity_x=col_rarity_x,
        col_name_x=col_name_x,
        col_banner_x=col_banner_x,
        col_time_x=col_time_x,
        table_span_x=table_span_x,
        modal_left=modal_left,
        modal_right=modal_right,
        pag_top=pag_top,
        pag_bottom=pag_bottom,
        pag_x0=pag_x0,
        pag_x1=pag_x1,
        prev_btn_norm=prev_btn,
        next_btn_norm=next_btn,
        detected_pool_type=detected_pool,
        detected_uid=detected_uid,
    )
    return geometry, page_info


def classify_row_visuals(
    img_rgb: np.ndarray,
    *,
    row_cy: float,
    row_pitch: float,
    geometry: TableGeometry,
) -> tuple[int | None, bool, bool]:
    """基于视觉像素判定单行的星级（3/4/5）、5★ 暖色底纹与红色 UP 角标。"""
    h, w, _ = img_rgb.shape
    span = geometry.table_span_x

    # 1. 5★ 行暖金底纹采样
    bg_x0 = max(0, round(geometry.col_name_x + 0.075 * span))
    bg_x1 = min(w, round(geometry.col_banner_x - 0.105 * span))
    bg_y0 = max(0, round(row_cy - 0.28 * row_pitch))
    bg_y1 = min(h, round(row_cy + 0.28 * row_pitch))
    warm_5star_bg = False
    if bg_x1 > bg_x0 + 3 and bg_y1 > bg_y0 + 3:
        bg_patch = img_rgb[bg_y0:bg_y1, bg_x0:bg_x1]
        med_r = float(np.median(bg_patch[:, :, 0]))
        med_b = float(np.median(bg_patch[:, :, 2]))
        warm_5star_bg = med_r > 228.0 and (med_r - med_b) > 15.0

    # 2. 品级列金色星星像素宽度测量
    st_x0 = max(0, round(geometry.col_rarity_x - 0.125 * span))
    st_x1 = min(w, round(geometry.col_rarity_x + 0.125 * span))
    st_y0 = max(0, round(row_cy - 0.40 * row_pitch))
    st_y1 = min(h, round(row_cy + 0.40 * row_pitch))
    detected_rarity: int | None = None
    if st_x1 > st_x0 + 4 and st_y1 > st_y0 + 4:
        patch = img_rgb[st_y0:st_y1, st_x0:st_x1]
        r = patch[:, :, 0].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        b = patch[:, :, 2].astype(np.int16)
        gold_mask = (r > 180) & (g > 130) & (b < 145) & ((r - b) > 65)
        col_hits = gold_mask.sum(axis=0)
        min_col_hits = max(2, round(0.055 * row_pitch))
        xs = np.where(col_hits >= min_col_hits)[0]
        if len(xs) > 0:
            span_px = int(xs[-1] - xs[0] + 1)
            norm_span = span_px / max(1.0, span)
            if norm_span >= 0.106 or (norm_span >= 0.097 and warm_5star_bg):
                detected_rarity = 5
            elif norm_span >= 0.082:
                detected_rarity = 4
            elif norm_span >= 0.045:
                detected_rarity = 3

    if detected_rarity is None and warm_5star_bg:
        detected_rarity = 5

    # 3. 红色 UP 角标视觉采样
    up_x0 = max(0, round(geometry.col_type_x - 0.095 * span))
    up_x1 = min(w, round(geometry.col_type_x - 0.015 * span))
    up_y0 = max(0, round(row_cy - 0.56 * row_pitch))
    up_y1 = min(h, round(row_cy - 0.02 * row_pitch))
    has_red_up = False
    if up_x1 > up_x0 + 2 and up_y1 > up_y0 + 2:
        up_patch = img_rgb[up_y0:up_y1, up_x0:up_x1]
        red_mask = (
            (up_patch[:, :, 0] > 195)
            & (up_patch[:, :, 1] < 105)
            & (up_patch[:, :, 2] < 115)
        )
        has_red_up = int(red_mask.sum()) >= 6

    return detected_rarity, warm_5star_bg, has_red_up


def _extract_rows_from_boxes(
    img_rgb: np.ndarray,
    boxes: Sequence[OcrBox],
    geometry: TableGeometry,
    config: ConfigBundle,
) -> tuple[list[ParsedGachaRow], tuple[int, int] | None]:
    """将表体 OCR 框按行聚类、列对齐，并结合视觉判星与词典纠错产出结构化行列表。"""
    h = geometry.height
    body_boxes: list[OcrBox] = []
    up_boxes: list[OcrBox] = []
    page_info: tuple[int, int] | None = None

    for box in boxes:
        if not box.text:
            continue
        if box.cy >= geometry.pag_top - 0.02 * h:
            pm = _PAGE_RE.match(box.text)
            if pm is not None:
                cur_p, tot_p = int(pm.group(1)), int(pm.group(2))
                if 1 <= cur_p <= max(1, tot_p):
                    page_info = (cur_p, tot_p)
            continue

        if box.cy <= geometry.header_bottom + 0.006 * h:
            continue
        if box.cx < geometry.modal_left or box.cx > geometry.modal_right:
            continue

        if box.text.strip().upper() == "UP" and box.cx < geometry.col_rarity_x:
            up_boxes.append(box)
            continue
        body_boxes.append(box)

    if not body_boxes:
        return [], page_info

    body_boxes.sort(key=lambda b: b.cy)
    clusters: list[list[OcrBox]] = []
    y_tol = max(10.0, 0.036 * h)
    for box in body_boxes:
        if not clusters:
            clusters.append([box])
            continue
        cur_cy = float(np.mean([b.cy for b in clusters[-1]]))
        if abs(box.cy - cur_cy) <= y_tol:
            clusters[-1].append(box)
        else:
            clusters.append([box])

    row_centers = [float(np.mean([b.cy for b in cl])) for cl in clusters]
    if len(row_centers) >= 2:
        diffs = [
            row_centers[i + 1] - row_centers[i]
            for i in range(len(row_centers) - 1)
            if row_centers[i + 1] - row_centers[i] > 0.04 * h
        ]
        row_pitch = float(np.median(diffs)) if diffs else (0.130 * geometry.table_span_x)
    else:
        row_pitch = 0.130 * geometry.table_span_x

    b_type_name = (geometry.col_rarity_x + geometry.col_name_x) * 0.5
    b_name_banner = (geometry.col_name_x + geometry.col_banner_x) * 0.5
    b_banner_time = (geometry.col_banner_x + geometry.col_time_x) * 0.5

    parsed_rows: list[ParsedGachaRow] = []
    for cl, row_cy in zip(clusters, row_centers, strict=True):
        type_parts: list[OcrBox] = []
        name_parts: list[OcrBox] = []
        banner_parts: list[OcrBox] = []
        time_parts: list[OcrBox] = []

        for box in sorted(cl, key=lambda b: b.x0):
            if box.cx < geometry.col_rarity_x:
                type_parts.append(box)
            elif box.cx < b_type_name:
                continue
            elif box.cx < b_name_banner:
                # 过滤紧贴星级列右侧溢出的纯星星噪声框（如 DBNet 误检的 "★★★"）
                if (
                    box.cx < geometry.col_name_x - 0.06 * geometry.table_span_x
                    and _PURE_STAR_NOISE_RE.match(box.text)
                ):
                    continue
                name_parts.append(box)
            elif box.cx < b_banner_time:
                banner_parts.append(box)
            else:
                time_parts.append(box)

        raw_time = " ".join(b.text for b in time_parts)
        pulled_at = parse_ocr_timestamp(raw_time)
        raw_name = "".join(b.text for b in name_parts).strip()
        if pulled_at is None or not raw_name:
            continue

        raw_type = "".join(b.text for b in type_parts)
        item_type = parse_ocr_item_type(raw_type)
        banner_name = "".join(b.text for b in banner_parts).strip() or None
        name_score = min((b.score for b in name_parts), default=0.0)

        ocr_up = any(
            (row_cy - 0.65 * row_pitch) <= ub.cy <= (row_cy + 0.15 * row_pitch) for ub in up_boxes
        )
        vis_rarity, _warm_bg, vis_red_up = classify_row_visuals(
            img_rgb,
            row_cy=row_cy,
            row_pitch=row_pitch,
            geometry=geometry,
        )
        has_up = ocr_up or vis_red_up

        if vis_rarity is not None:
            rarity = vis_rarity
        else:
            exact_item = config.find_item(raw_name)
            rarity = exact_item.rarity if exact_item is not None else 3

        final_name, corrected = fuzzy_correct_item_name(
            raw_name,
            item_type=item_type,
            rarity=rarity,
            score=name_score,
            config=config,
        )
        if item_type == ItemType.UNKNOWN:
            dict_item = config.find_item(final_name)
            if dict_item is not None:
                item_type = dict_item.item_type

        parsed_rows.append(
            ParsedGachaRow(
                item_type=item_type,
                rarity=rarity,
                item_name=final_name,
                raw_item_name=raw_name,
                name_score=name_score,
                banner_name=banner_name,
                pulled_at=pulled_at,
                has_up_badge=has_up,
                corrected_by_dict=corrected,
            )
        )

    return parsed_rows, page_info


def parse_gacha_page_image(
    image: Image.Image,
    *,
    config: ConfigBundle,
    backend: OcrBackend,
    geometry: TableGeometry | None = None,
) -> ParsedGachaPage:
    """解析单帧游戏画面或截图，返回结构化记录、页码、卡池类型与标定几何参数。"""
    img_rgb = np.asarray(image.convert("RGB"))
    h, w, _ = img_rgb.shape

    if geometry is not None and geometry.width == w and geometry.height == h:
        crop_x0 = max(0, geometry.modal_left - 8)
        crop_y0 = max(0, int(geometry.header_bottom) - 4)
        crop_x1 = min(w, geometry.modal_right + 8)
        crop_y1 = min(h, geometry.pag_bottom + 8)
        crop = img_rgb[crop_y0:crop_y1, crop_x0:crop_x1]
        raw_boxes = backend.recognize(crop)
        shifted = [
            OcrBox(
                x0=b.x0 + crop_x0,
                y0=b.y0 + crop_y0,
                x1=b.x1 + crop_x0,
                y1=b.y1 + crop_y0,
                text=b.text,
                score=b.score,
            )
            for b in raw_boxes
        ]
        rows, page_info = _extract_rows_from_boxes(img_rgb, shifted, geometry, config)
        if rows:
            cur_p = page_info[0] if page_info else None
            tot_p = page_info[1] if page_info else None
            return ParsedGachaPage(
                rows=rows,
                pool_type=geometry.detected_pool_type,
                current_page=cur_p,
                total_pages=tot_p,
                uid=geometry.detected_uid,
                geometry=geometry,
            )

    full_boxes = backend.recognize(img_rgb)
    calibrated, header_page_info = calibrate_table_geometry(img_rgb, full_boxes)
    rows, body_page_info = _extract_rows_from_boxes(img_rgb, full_boxes, calibrated, config)
    page_info = body_page_info or header_page_info
    return ParsedGachaPage(
        rows=rows,
        pool_type=calibrated.detected_pool_type,
        current_page=page_info[0] if page_info else None,
        total_pages=page_info[1] if page_info else None,
        uid=calibrated.detected_uid,
        geometry=calibrated,
    )


# =============================================================================
# 增量重叠早停与分钟级同批定序
# =============================================================================


def find_incremental_overlap(
    scanned_newest_first: Sequence[ParsedGachaRow],
    existing_newest_first: Sequence[ExistingRecordBrief],
) -> tuple[int, dict[str, int]] | None:
    """在最新优先的 OCR 流中寻找与本地 SQLite 头部历史精确重合的截断锚点。"""
    if not scanned_newest_first or not existing_newest_first:
        return None

    latest_db_time = existing_newest_first[0][0]
    min_anchor = min(3, len(existing_newest_first))

    def _same_pull(row: ParsedGachaRow, db_rec: ExistingRecordBrief) -> bool:
        return (
            row.pulled_at == db_rec[0]
            and row.item_name == db_rec[1]
            and row.rarity == db_rec[2]
        )

    for start in range(len(scanned_newest_first)):
        if scanned_newest_first[start].pulled_at > latest_db_time:
            continue
        rem = len(scanned_newest_first) - start
        cmp_len = min(rem, len(existing_newest_first))
        if cmp_len < min_anchor:
            if not (
                cmp_len >= 2
                and scanned_newest_first[-1].pulled_at < latest_db_time
                and all(
                    _same_pull(scanned_newest_first[start + k], existing_newest_first[k])
                    for k in range(cmp_len)
                )
            ):
                continue
        elif not all(
            _same_pull(scanned_newest_first[start + k], existing_newest_first[k])
            for k in range(cmp_len)
        ):
            continue

        seq_offsets: dict[str, int] = {}
        for t, _name, _rarity, seq in existing_newest_first:
            if t == latest_db_time:
                seq_offsets[t] = max(seq_offsets.get(t, 0), seq + 1)
        return start, seq_offsets

    return None


def rows_to_raw_pull_records(
    newest_first_rows: Sequence[ParsedGachaRow],
    *,
    pool_type: PoolType,
    config: ConfigBundle,
    minute_seq_offsets: Mapping[str, int] | None = None,
) -> list[RawPullRecord]:
    """将最新优先的 OCR 行逆序为时间正序，并赋予稳定的分钟内 seq_in_batch 与 UP 状态。"""
    chronological = list(reversed(newest_first_rows))
    is_limited_pool = config.rules.pools[pool_type].rate_up_share_5star is not None
    offsets = dict(minute_seq_offsets) if minute_seq_offsets else {}

    minute_counters: dict[str, int] = {}
    records: list[RawPullRecord] = []
    for row in chronological:
        seq = minute_counters.get(row.pulled_at, offsets.get(row.pulled_at, 0))
        minute_counters[row.pulled_at] = seq + 1

        matched_banner = config.match_banner(pool_type, row.pulled_at, item_name=row.item_name)
        banner_id = matched_banner.banner_id if matched_banner is not None else row.banner_name

        is_rate_up: bool | None = None
        if is_limited_pool and row.rarity in (4, 5):
            is_rate_up = bool(row.has_up_badge)

        records.append(
            RawPullRecord(
                remote_id=None,
                pool_type=pool_type,
                banner_id=banner_id,
                item_name=row.item_name,
                item_type=row.item_type,
                rarity=row.rarity,
                is_rate_up=is_rate_up,
                pulled_at=row.pulled_at,
                seq_in_batch=seq,
            )
        )
    return records


def _extract_flip_signature(
    image: Image.Image,
    geometry: TableGeometry,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """提取高信噪比翻页检测三联裁剪区（名字列、页码区、品级列），避免大面积静态背景稀释差异。"""
    arr = np.asarray(image.convert("RGB"), dtype=np.int16)
    h, w, _ = arr.shape
    span = geometry.table_span_x
    y0 = max(0, min(h - 1, int(geometry.header_bottom)))
    y1 = max(y0 + 1, min(h, geometry.pag_top))

    nx0 = max(0, min(w - 1, round(geometry.col_name_x - 0.095 * span)))
    nx1 = max(nx0 + 1, min(w, round(geometry.col_name_x + 0.095 * span)))
    name_crop = arr[y0:y1, nx0:nx1]

    rx0 = max(0, min(w - 1, round(geometry.col_rarity_x - 0.125 * span)))
    rx1 = max(rx0 + 1, min(w, round(geometry.col_rarity_x + 0.125 * span)))
    rarity_crop = arr[y0:y1, rx0:rx1]

    py0 = max(0, min(h - 1, geometry.pag_top))
    py1 = max(py0 + 1, min(h, geometry.pag_bottom))
    px0 = max(0, min(w - 1, geometry.pag_x0))
    px1 = max(px0 + 1, min(w, geometry.pag_x1))
    pag_crop = arr[py0:py1, px0:px1]
    return name_crop, pag_crop, rarity_crop


def _count_changed_pixels(a: np.ndarray, b: np.ndarray, *, threshold: int = 28) -> int:
    if a.shape != b.shape:
        return 10_000
    return int((np.abs(a - b).max(axis=2) > threshold).sum())


def _has_page_flipped(
    cur_sig: tuple[np.ndarray, np.ndarray, np.ndarray],
    prev_sig: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> bool:
    """判定翻页是否已发生：即使相邻两页全为同分钟 3★ 秘纹，页码或名字列像素数变化也极其显著。"""
    name_diff = _count_changed_pixels(cur_sig[0], prev_sig[0])
    pag_diff = _count_changed_pixels(cur_sig[1], prev_sig[1])
    rarity_diff = _count_changed_pixels(cur_sig[2], prev_sig[2])
    return pag_diff >= 12 or name_diff >= 40 or rarity_diff >= 40


def _has_page_settled(
    cur_sig: tuple[np.ndarray, np.ndarray, np.ndarray],
    prev_sig: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> bool:
    """判定翻页动画是否已经渲染静止。"""
    name_diff = _count_changed_pixels(cur_sig[0], prev_sig[0])
    pag_diff = _count_changed_pixels(cur_sig[1], prev_sig[1])
    rarity_diff = _count_changed_pixels(cur_sig[2], prev_sig[2])
    return pag_diff <= 4 and name_diff <= 15 and rarity_diff <= 15


# =============================================================================
# 主采集器（窗口单页 / 自动翻页连扫 / 本地截图文件批量导入）
# =============================================================================


class OcrGachaCollector(BaseCollector):
    """《星塔旅人》离线画面 OCR 采集器（支持自动翻页、免管理员手动翻页监听与单页识别）。"""

    def __init__(
        self,
        *,
        config: ConfigBundle,
        auto_paginate: bool = True,
        watch_manual_flip: bool = False,
        fallback_pool_type: PoolType = PoolType.LIMITED_TREKKER,
        override_pool_type: PoolType | None = None,
        incremental: bool = True,
        existing_recent_records: Mapping[PoolType, Sequence[ExistingRecordBrief]] | None = None,
        existing_recent_by_uid: Mapping[str, Mapping[PoolType, Sequence[ExistingRecordBrief]]]
        | None = None,
        max_pages: int = 250,
        click_settle_sec: float = 0.28,
        page_turn_timeout_sec: float = 4.0,
        watch_poll_sec: float = 0.12,
        region: Region = Region.CN,
        window_controller: WindowController | None = None,
        ocr_backend: OcrBackend | None = None,
        cancel_check: Callable[[], bool] | None = None,
        finish_check: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.auto_paginate = auto_paginate and not watch_manual_flip
        self.watch_manual_flip = watch_manual_flip
        self.fallback_pool_type = fallback_pool_type
        self.override_pool_type = override_pool_type
        self.incremental = incremental
        self.existing_recent_records = existing_recent_records or {}
        self.existing_recent_by_uid = existing_recent_by_uid or {}
        self.max_pages = max(1, min(2000, max_pages))
        self.click_settle_sec = max(0.10, min(3.0, click_settle_sec))
        self.page_turn_timeout_sec = max(1.0, min(15.0, page_turn_timeout_sec))
        self.watch_poll_sec = max(0.0, min(1.0, watch_poll_sec))
        self.region = region
        self.window_controller: WindowController = window_controller or Win32WindowController()
        self.ocr_backend: OcrBackend = ocr_backend or RapidOcrBackend()
        self.cancel_check = cancel_check
        self.finish_check = finish_check

    def _check_cancelled(
        self,
        *,
        hwnd: int | None = None,
        expected_cursor: tuple[int, int] | None = None,
    ) -> None:
        if self.cancel_check is not None and self.cancel_check():
            raise SyncCancelledError("画面 OCR 采集已被用户取消。")
        if self.auto_paginate and hwnd is not None:
            if self.window_controller.is_escape_pressed():
                raise SyncCancelledError("检测到按下 Esc 键，已安全停止自动翻页采集。")
            if expected_cursor is not None:
                fg = self.window_controller.get_foreground_hwnd()
                if fg and fg != hwnd:
                    raise SyncCancelledError("检测到游戏窗口失去焦点，已安全停止自动翻页采集。")
                cur_x, cur_y = self.window_controller.get_cursor_pos()
                dist = math.hypot(cur_x - expected_cursor[0], cur_y - expected_cursor[1])
                if dist > _MOUSE_FAILSAFE_DISTANCE_PX:
                    raise SyncCancelledError("检测到手动移动鼠标，已安全停止自动翻页采集。")

    def _is_manual_watch_finished(self) -> bool:
        if self.finish_check is not None and self.finish_check():
            return True
        return self.window_controller.is_escape_pressed()

    def _wait_for_page_flip(
        self,
        hwnd: int,
        prev_sig: tuple[np.ndarray, np.ndarray, np.ndarray],
        geometry: TableGeometry,
        expected_cursor: tuple[int, int],
    ) -> Image.Image | None:
        """点击翻页后基于紧裁名字列/页码区变化像素数快速等待画面翻页并静止。"""
        time.sleep(self.click_settle_sec)
        deadline = time.monotonic() + self.page_turn_timeout_sec
        changed_frame: Image.Image | None = None
        last_sig: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None

        while time.monotonic() < deadline:
            self._check_cancelled(hwnd=hwnd, expected_cursor=expected_cursor)
            frame = self.window_controller.capture_client(hwnd)
            cur_sig = _extract_flip_signature(frame, geometry)
            if _has_page_flipped(cur_sig, prev_sig):
                if changed_frame is not None and last_sig is not None and _has_page_settled(
                    cur_sig, last_sig
                ):
                    return frame
                changed_frame = frame
                last_sig = cur_sig
            time.sleep(0.05)

        return changed_frame

    def collect(
        self,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> CollectedPayload:
        """截取《星塔旅人》游戏窗口招募记录界面，支持单页或自动翻页全量/增量采集。"""

        def _emit(
            stage: str,
            message: str,
            *,
            pool_type: PoolType | None = None,
            page: int = 0,
            fetched: int = 0,
        ) -> None:
            if on_progress is not None:
                on_progress(
                    SyncProgress(
                        stage=stage,
                        pool_type=pool_type,
                        page=page,
                        fetched_in_pool=fetched,
                        message=message,
                    )
                )

        self._check_cancelled()
        _emit("locate", "正在探测运行中的《星塔旅人》游戏窗口（xtlr.exe）…")
        win = self.window_controller.find_window()
        if win is None:
            raise CollectorError(
                "未检测到正在运行的《星塔旅人》游戏窗口（xtlr.exe）。"
                "请先启动游戏并打开「招募记录」页面后再重试。"
            )

        if (
            self.auto_paginate
            and win.is_elevated
            and not self.window_controller.is_self_elevated()
        ):
            raise CollectorError(
                f"检测到《星塔旅人》（{win.process_name}）正以管理员权限运行，"
                "Windows 安全机制（UIPI）会拦截普通权限程序的自动翻页点击。\n"
                "请任选其一：\n"
                "1. 点击「手动翻页监听连扫（免管理员）」，在游戏里连点下一页即可自动抓拍识别；\n"
                "2. 或点击「以管理员重启」通过 UAC 授权后再启用自动翻页连扫。"
            )

        _emit(
            "activate",
            f"已定位游戏窗口「{win.title}」（{win.process_name}），正在置前并准备识别…",
        )
        self.window_controller.activate_window(win.hwnd, settle_sec=0.32)
        self._check_cancelled()

        first_img = self.window_controller.capture_client(win.hwnd)
        first_page = parse_gacha_page_image(
            first_img,
            config=self.config,
            backend=self.ocr_backend,
            geometry=None,
        )
        if not first_page.rows:
            raise CollectorError(
                "已识别到招募记录表头，但当前页面未解析到任何抽卡记录行（卡池可能为空）。"
            )

        pool_type = self.override_pool_type or first_page.pool_type or self.fallback_pool_type
        pool_name = self.config.rules.pools[pool_type].display_name
        uid = first_page.uid
        geometry = first_page.geometry

        all_rows: list[ParsedGachaRow] = list(first_page.rows)
        early_stopped: list[PoolType] = []
        seq_offsets: dict[str, int] = {}
        includes_page_1 = first_page.current_page == 1
        reached_last_page = bool(
            first_page.current_page is not None
            and first_page.total_pages is not None
            and first_page.current_page >= first_page.total_pages
        )
        if uid and uid in self.existing_recent_by_uid:
            existing_for_pool = self.existing_recent_by_uid[uid].get(pool_type, ())
        else:
            existing_for_pool = self.existing_recent_records.get(pool_type, ())

        page_tag = (
            f"{first_page.current_page}/{first_page.total_pages}"
            if first_page.current_page and first_page.total_pages
            else "第 1 页"
        )
        _emit(
            "ocr_page",
            f"[{pool_name}] 已识别 {page_tag}（本页 {len(first_page.rows)} 条 · "
            f"UID {mask_uid_for_log(uid)}）",
            pool_type=pool_type,
            page=first_page.current_page or 1,
            fetched=len(all_rows),
        )

        if self.incremental and existing_for_pool:
            overlap = find_incremental_overlap(all_rows, existing_for_pool)
            if overlap is not None:
                cut_idx, seq_offsets = overlap
                all_rows = all_rows[:cut_idx]
                early_stopped.append(pool_type)
                _emit(
                    "early_stop",
                    f"[{pool_name}] 第 1 页命中本地历史锚点，增量早停（新增 {len(all_rows)} 条）。",
                    pool_type=pool_type,
                    page=1,
                    fetched=len(all_rows),
                )

        if self.watch_manual_flip and not early_stopped:
            collected_pages: list[ParsedGachaPage] = [first_page]
            seen_keys: set[tuple[int | None, tuple[tuple[str, int, str], ...]]] = {
                (first_page.current_page, first_page.signature)
            }
            last_captured_sig = _extract_flip_signature(first_img, geometry)
            candidate_sig: tuple[np.ndarray, np.ndarray, np.ndarray] | None = None
            stop_watch = reached_last_page

            if not stop_watch:
                _emit(
                    "ocr_watch",
                    f"[{pool_name}] 监听已开启（当前 {page_tag}）："
                    "切回游戏连点「>」翻页自动捕获，翻完按 Esc 或点「完成并入库」。",
                    pool_type=pool_type,
                    page=first_page.current_page or 1,
                    fetched=len(all_rows),
                )

            pending: deque[Future[ParsedGachaPage]] = deque()
            with ThreadPoolExecutor(max_workers=1) as pool_exec:

                def _consume_ready(*, wait_all: bool) -> bool:
                    nonlocal all_rows, seq_offsets, reached_last_page
                    while pending and (wait_all or pending[0].done()):
                        fut = pending.popleft()
                        try:
                            cur_p_obj = fut.result()
                        except Exception:
                            continue
                        if not cur_p_obj.rows:
                            continue
                        pkey = (cur_p_obj.current_page, cur_p_obj.signature)
                        if pkey in seen_keys:
                            continue
                        seen_keys.add(pkey)
                        collected_pages.append(cur_p_obj)
                        all_rows.extend(cur_p_obj.rows)

                        p_label = (
                            f"{cur_p_obj.current_page}/{cur_p_obj.total_pages}"
                            if cur_p_obj.current_page and cur_p_obj.total_pages
                            else f"第 {len(collected_pages)} 页"
                        )
                        _emit(
                            "ocr_watch_page",
                            f"[{pool_name}] 已自动捕获 {p_label}（累计 {len(all_rows)} 条 · "
                            "继续翻页，按 Esc 或点「完成并入库」保存）",
                            pool_type=pool_type,
                            page=cur_p_obj.current_page or len(collected_pages),
                            fetched=len(all_rows),
                        )

                        if self.incremental and existing_for_pool:
                            ov = find_incremental_overlap(all_rows, existing_for_pool)
                            if ov is not None:
                                c_idx, seq_offsets = ov
                                all_rows = all_rows[:c_idx]
                                early_stopped.append(pool_type)
                                _emit(
                                    "early_stop",
                                    f"[{pool_name}] 监听在 {p_label} 命中历史锚点，自动结束"
                                    f"（新增 {len(all_rows)} 条）。",
                                    pool_type=pool_type,
                                    page=cur_p_obj.current_page or len(collected_pages),
                                    fetched=len(all_rows),
                                )
                                return True

                        if (
                            cur_p_obj.current_page is not None
                            and cur_p_obj.total_pages is not None
                            and cur_p_obj.current_page >= cur_p_obj.total_pages
                        ):
                            reached_last_page = True
                            _emit(
                                "ocr_done_pages",
                                f"[{pool_name}] 已捕获到末页 {p_label}，自动完成识别！",
                                pool_type=pool_type,
                                page=cur_p_obj.current_page,
                                fetched=len(all_rows),
                            )
                            return True
                        if len(collected_pages) >= self.max_pages:
                            return True
                    return False

                while not stop_watch:
                    self._check_cancelled()
                    if self._is_manual_watch_finished():
                        _emit(
                            "ocr_watch_finish",
                            f"[{pool_name}] 收到结束信号，正在完成队列中剩余页面识别并入库…",
                            pool_type=pool_type,
                            page=len(collected_pages),
                            fetched=len(all_rows),
                        )
                        break

                    frame = self.window_controller.capture_client(win.hwnd)
                    cur_sig = _extract_flip_signature(frame, geometry)
                    if _has_page_flipped(cur_sig, last_captured_sig):
                        if candidate_sig is not None and _has_page_settled(
                            cur_sig, candidate_sig
                        ):
                            pending.append(
                                pool_exec.submit(
                                    parse_gacha_page_image,
                                    frame,
                                    config=self.config,
                                    backend=self.ocr_backend,
                                    geometry=geometry,
                                )
                            )
                            last_captured_sig = cur_sig
                            candidate_sig = None
                        else:
                            candidate_sig = cur_sig
                    else:
                        candidate_sig = None

                    if _consume_ready(wait_all=False):
                        break
                    if self.watch_poll_sec > 0:
                        time.sleep(self.watch_poll_sec)

                if not early_stopped:
                    _consume_ready(wait_all=True)

            if not early_stopped and len(collected_pages) > 1 and all(
                p.current_page is not None for p in collected_pages
            ):
                collected_pages.sort(key=lambda p: p.current_page or 0)
                includes_page_1 = collected_pages[0].current_page == 1
                all_rows = [row for p in collected_pages for row in p.rows]

        if self.auto_paginate and not early_stopped:
            if geometry.next_btn_norm is None:
                _emit(
                    "ocr_warn",
                    f"[{pool_name}] 未检测到下一页按钮，本次仅保存当前页 {len(all_rows)} 条。",
                    pool_type=pool_type,
                    page=1,
                    fetched=len(all_rows),
                )
            else:
                auto_pages: list[ParsedGachaPage] = [first_page]
                seen_page_nums: set[int] = (
                    {first_page.current_page} if first_page.current_page is not None else set()
                )
                prev_page = first_page
                prev_sig = _extract_flip_signature(first_img, geometry)
                expected_cursor: tuple[int, int] | None = None
                loop_started = time.monotonic()

                if self.window_controller.get_foreground_hwnd() != win.hwnd:
                    self.window_controller.activate_window(win.hwnd, settle_sec=0.18)

                _emit(
                    "ocr_click_ready",
                    (
                        f"[{pool_name}] 已标定下一页按钮 "
                        f"({geometry.next_btn_norm[0]:.3f}, {geometry.next_btn_norm[1]:.3f})，"
                        "开始自动翻页…"
                    ),
                    pool_type=pool_type,
                    page=first_page.current_page or 1,
                    fetched=len(all_rows),
                )

                while len(auto_pages) < self.max_pages:
                    if (
                        prev_page.current_page is not None
                        and prev_page.total_pages is not None
                        and prev_page.current_page >= prev_page.total_pages
                    ):
                        reached_last_page = True
                        break

                    # 尝试点击下一页（重试前先复检画面是否已延迟翻页，防重复点击跳页）
                    next_img: Image.Image | None = None
                    cur_page: ParsedGachaPage | None = None
                    for attempt in range(3):
                        self._check_cancelled(hwnd=win.hwnd, expected_cursor=expected_cursor)
                        cand_img: Image.Image | None = None
                        if attempt > 0:
                            time.sleep(0.15)
                            late_img = self.window_controller.capture_client(win.hwnd)
                            if _has_page_flipped(
                                _extract_flip_signature(late_img, geometry), prev_sig
                            ):
                                cand_img = late_img
                        if cand_img is None:
                            expected_cursor = self.window_controller.click_normalized(
                                win.hwnd,
                                geometry.next_btn_norm[0],
                                geometry.next_btn_norm[1],
                            )
                            cand_img = self._wait_for_page_flip(
                                win.hwnd, prev_sig, geometry, expected_cursor
                            )
                        if cand_img is None:
                            if attempt < 2:
                                continue
                            break
                        cand_page = parse_gacha_page_image(
                            cand_img,
                            config=self.config,
                            backend=self.ocr_backend,
                            geometry=geometry,
                        )
                        same_num = (
                            cand_page.current_page is not None
                            and prev_page.current_page is not None
                            and cand_page.current_page == prev_page.current_page
                        )
                        if (
                            not cand_page.rows
                            or same_num
                            or cand_page.signature == prev_page.signature
                        ):
                            if attempt < 2:
                                continue
                            break
                        next_img = cand_img
                        cur_page = cand_page
                        break

                    if next_img is None or cur_page is None:
                        if prev_page.total_pages is None or (
                            prev_page.current_page is not None
                            and prev_page.current_page >= prev_page.total_pages
                        ):
                            reached_last_page = True
                            done_msg = (
                                f"[{pool_name}] 画面不再翻页，到达末页（共 {len(auto_pages)} 页）。"
                            )
                        else:
                            cur_label = (
                                f"{prev_page.current_page}/{prev_page.total_pages}"
                                if prev_page.current_page is not None
                                else f"第 {len(auto_pages)} 页"
                            )
                            done_msg = (
                                f"[{pool_name}] 在 {cur_label} 连续 3 次尝试后画面仍未翻动，"
                                f"已安全结束并保存已扫 {len(auto_pages)} 页。"
                            )
                        _emit(
                            "ocr_done_pages",
                            done_msg,
                            pool_type=pool_type,
                            page=prev_page.current_page or len(auto_pages),
                            fetched=len(all_rows),
                        )
                        break

                    # 跳页自愈：若偶发误跳 1 页（例如 11 -> 13），自动回点 `<` 补扫第 12 页
                    if (
                        prev_page.current_page is not None
                        and cur_page.current_page is not None
                        and cur_page.current_page == prev_page.current_page + 2
                        and geometry.prev_btn_norm is not None
                    ):
                        missed_num = prev_page.current_page + 1
                        _emit(
                            "ocr_recover",
                            f"[{pool_name}] 检测到跳至第 {cur_page.current_page} 页，"
                            f"自动回退补扫第 {missed_num} 页…",
                            pool_type=pool_type,
                            page=missed_num,
                            fetched=len(all_rows),
                        )
                        cur_sig_tmp = _extract_flip_signature(next_img, geometry)
                        self._check_cancelled(hwnd=win.hwnd, expected_cursor=expected_cursor)
                        expected_cursor = self.window_controller.click_normalized(
                            win.hwnd,
                            geometry.prev_btn_norm[0],
                            geometry.prev_btn_norm[1],
                        )
                        back_img = self._wait_for_page_flip(
                            win.hwnd, cur_sig_tmp, geometry, expected_cursor
                        )
                        if back_img is not None:
                            back_page = parse_gacha_page_image(
                                back_img,
                                config=self.config,
                                backend=self.ocr_backend,
                                geometry=geometry,
                            )
                            if (
                                back_page.rows
                                and back_page.current_page == missed_num
                                and missed_num not in seen_page_nums
                            ):
                                seen_page_nums.add(missed_num)
                                auto_pages.append(back_page)
                                all_rows.extend(back_page.rows)
                                prev_page = back_page
                                prev_sig = _extract_flip_signature(back_img, geometry)
                                continue
                            if back_page.rows:
                                # 若回点后落回其他已见页（例如原页），同步当前画面状态避免脱步
                                prev_page = back_page
                                prev_sig = _extract_flip_signature(back_img, geometry)
                                continue

                    if (
                        cur_page.current_page is not None
                        and cur_page.current_page in seen_page_nums
                    ):
                        prev_page = cur_page
                        prev_sig = _extract_flip_signature(next_img, geometry)
                        continue

                    if cur_page.current_page is not None:
                        seen_page_nums.add(cur_page.current_page)
                    auto_pages.append(cur_page)
                    all_rows.extend(cur_page.rows)
                    prev_page = cur_page
                    prev_sig = _extract_flip_signature(next_img, geometry)

                    eta_hint = ""
                    if cur_page.current_page and cur_page.total_pages:
                        rem_pages = max(
                            0,
                            min(cur_page.total_pages, self.max_pages) - cur_page.current_page,
                        )
                        avg_sec = (time.monotonic() - loop_started) / max(1, len(auto_pages) - 1)
                        if rem_pages > 0:
                            eta_hint = f" · 预计剩余 {round(rem_pages * avg_sec)} 秒"
                        p_str = f"{cur_page.current_page}/{cur_page.total_pages}"
                        if cur_page.current_page >= cur_page.total_pages:
                            reached_last_page = True
                    else:
                        p_str = f"第 {len(auto_pages)} 页"

                    _emit(
                        "ocr_page",
                        f"[{pool_name}] 已识别 {p_str}（累计 {len(all_rows)} 条{eta_hint} · "
                        "按 Esc 或移鼠可中止）",
                        pool_type=pool_type,
                        page=cur_page.current_page or len(auto_pages),
                        fetched=len(all_rows),
                    )

                    if self.incremental and existing_for_pool:
                        overlap = find_incremental_overlap(all_rows, existing_for_pool)
                        if overlap is not None:
                            cut_idx, seq_offsets = overlap
                            all_rows = all_rows[:cut_idx]
                            early_stopped.append(pool_type)
                            _emit(
                                "early_stop",
                                (
                                    f"[{pool_name}] 在 {p_str} 命中历史锚点，触发增量早停"
                                    f"（新增 {len(all_rows)} 条）。"
                                ),
                                pool_type=pool_type,
                                page=cur_page.current_page or len(auto_pages),
                                fetched=len(all_rows),
                            )
                            break

                if not early_stopped and len(auto_pages) > 1 and all(
                    p.current_page is not None for p in auto_pages
                ):
                    auto_pages.sort(key=lambda p: p.current_page or 0)
                    includes_page_1 = auto_pages[0].current_page == 1
                    all_rows = [row for p in auto_pages for row in p.rows]

        raw_records = rows_to_raw_pull_records(
            all_rows,
            pool_type=pool_type,
            config=self.config,
            minute_seq_offsets=seq_offsets,
        )
        reconcile_windows: dict[PoolType, tuple[str, str, bool, bool]] = {}
        if raw_records and not early_stopped:
            times = [r.pulled_at for r in raw_records]
            reconcile_windows[pool_type] = (
                min(times),
                max(times),
                includes_page_1,
                reached_last_page,
            )

        if self.watch_manual_flip:
            mode_desc = "手动翻页监听 OCR"
        elif self.auto_paginate:
            mode_desc = "自动翻页 OCR"
        else:
            mode_desc = "单页画面 OCR"
        return CollectedPayload(
            uid=uid,
            nickname=f"旅人 {uid[-4:]}" if uid and len(uid) >= 4 else None,
            region=self.region,
            source=RecordSource.OCR,
            masked_source_hint=f"{mode_desc}（{pool_name} · UID {mask_uid_for_log(uid)}）",
            items=raw_records,
            early_stopped_pools=early_stopped,
            ocr_reconcile_windows=reconcile_windows,
        )


def import_gacha_screenshots(
    image_paths: Sequence[Path | str],
    *,
    config: ConfigBundle,
    fallback_pool_type: PoolType = PoolType.LIMITED_TREKKER,
    override_pool_type: PoolType | None = None,
    region: Region = Region.CN,
    ocr_backend: OcrBackend | None = None,
    on_progress: ProgressCallback | None = None,
    max_files: int = MAX_SCREENSHOT_FILES,
    max_file_bytes: int = MAX_SCREENSHOT_BYTES,
    max_pixels: int = MAX_SCREENSHOT_PIXELS,
) -> CollectedPayload:
    """批量识别一张或多张本地游戏截图并按识别页码自动排序合并（带防解压炸弹与体积上限防护）。"""
    paths = [Path(p) for p in image_paths]
    if not paths:
        raise CollectorError("未选择任何待识别的游戏截图文件。")
    if len(paths) > max_files:
        raise CollectorError(f"单次导入截图数量（{len(paths)} 张）超过安全上限 {max_files} 张。")

    backend = ocr_backend or RapidOcrBackend()
    parsed_pages: list[tuple[int, ParsedGachaPage, str]] = []

    for idx, img_path in enumerate(paths, start=1):
        if is_unc_or_device_path(img_path):
            raise CollectorError(f"安全拦截：截图路径禁止使用 UNC 网络路径或设备路径：{img_path}")
        if img_path.is_symlink():
            raise CollectorError(f"安全拦截：禁止导入符号链接截图文件：{img_path.name}")
        if not img_path.is_file():
            raise CollectorError(f"截图文件不存在或不是普通文件：{img_path}")
        file_size = img_path.stat().st_size
        if file_size > max_file_bytes:
            raise CollectorError(
                f"截图 {img_path.name} 体积过大（{file_size // (1024 * 1024)} MB），"
                f"超过安全上限 {max_file_bytes // (1024 * 1024)} MB。"
            )
        try:
            with Image.open(img_path) as raw_img:
                width, height = raw_img.size
                if width <= 0 or height <= 0 or (width * height) > max_pixels:
                    raise CollectorError(
                        f"截图 {img_path.name} 分辨率异常（{width}×{height}），"
                        f"超过安全像素上限 {max_pixels:,}。"
                    )
                page = parse_gacha_page_image(
                    raw_img,
                    config=config,
                    backend=backend,
                    geometry=None,
                )
        except CollectorError:
            raise
        except (Image.DecompressionBombError, UnidentifiedImageError, OSError) as exc:
            raise CollectorError(f"截图 {img_path.name} 无法安全解析：{exc}") from exc
        if page.rows:
            parsed_pages.append((idx, page, img_path.name))
        if on_progress is not None:
            p_str = (
                f"第 {page.current_page}/{page.total_pages} 页"
                if page.current_page and page.total_pages
                else f"图片 {idx}/{len(paths)}"
            )
            on_progress(
                SyncProgress(
                    stage="ocr_file",
                    pool_type=override_pool_type or page.pool_type or fallback_pool_type,
                    page=idx,
                    fetched_in_pool=sum(len(p.rows) for _, p, _ in parsed_pages),
                    message=f"已识别截图 {img_path.name}（{p_str}，{len(page.rows)} 条记录）",
                )
            )

    if not parsed_pages:
        raise CollectorError("所选截图中未能解析到任何有效的招募记录。")

    parsed_pages.sort(
        key=lambda item: (
            0 if item[1].current_page is not None else 1,
            item[1].current_page if item[1].current_page is not None else item[0],
            item[0],
        )
    )

    grouped_pages: dict[PoolType, list[ParsedGachaPage]] = {}
    seen_page_keys: set[tuple[PoolType, int | None, tuple[tuple[str, int, str], ...]]] = set()
    detected_uid: str | None = None

    for _, page, _ in parsed_pages:
        if detected_uid is None and page.uid:
            detected_uid = page.uid
        pt = override_pool_type or page.pool_type or fallback_pool_type
        page_key = (pt, page.current_page, page.signature)
        if page_key in seen_page_keys:
            continue
        seen_page_keys.add(page_key)
        grouped_pages.setdefault(pt, []).append(page)

    all_records: list[RawPullRecord] = []
    reconcile_windows: dict[PoolType, tuple[str, str, bool, bool]] = {}
    for pt, pt_pages in grouped_pages.items():
        rows = [row for p in pt_pages for row in p.rows]
        pt_recs = rows_to_raw_pull_records(
            rows,
            pool_type=pt,
            config=config,
        )
        all_records.extend(pt_recs)
        if pt_recs:
            times = [r.pulled_at for r in pt_recs]
            has_p1 = pt_pages[0].current_page == 1
            last_p = pt_pages[-1]
            has_last = bool(
                last_p.current_page is not None
                and last_p.total_pages is not None
                and last_p.current_page >= last_p.total_pages
            )
            reconcile_windows[pt] = (min(times), max(times), has_p1, has_last)

    return CollectedPayload(
        uid=detected_uid,
        nickname=(
            f"旅人 {detected_uid[-4:]}" if detected_uid and len(detected_uid) >= 4 else None
        ),
        region=region,
        source=RecordSource.OCR,
        masked_source_hint=(
            f"本地截图 OCR（{len(paths)} 张 · UID {mask_uid_for_log(detected_uid)}）"
        ),
        items=all_records,
        ocr_reconcile_windows=reconcile_windows,
    )
