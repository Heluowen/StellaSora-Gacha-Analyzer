"""离线画面 OCR 采集测试：表头标定、视觉判星、词典纠错、自动翻页早停与安全熔断。"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from stella_gacha.collectors.base import CollectedPayload, RawPullRecord, SyncCancelledError
from stella_gacha.collectors.dedup import persist_collected_payload
from stella_gacha.collectors.ocr_collector import (
    OcrBox,
    OcrGachaCollector,
    ParsedGachaRow,
    find_incremental_overlap,
    fuzzy_correct_item_name,
    import_gacha_screenshots,
    map_pool_title_to_type,
    mask_uid_for_log,
    parse_gacha_page_image,
    parse_ocr_timestamp,
)
from stella_gacha.collectors.window_capture import GameWindowInfo
from stella_gacha.config_loader import ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    AccountCreate,
    GachaRecordCreate,
    ItemType,
    PoolType,
    RecordFilter,
    RecordSource,
    Region,
    compute_record_hash,
)
from stella_gacha.paths import get_app_paths
from stella_gacha.ui.main_window import MainWindow
from stella_gacha.ui.state import AppState

_W, _H = 1280, 720
_ROW_YS = (0.414, 0.488, 0.564, 0.636, 0.713)


def _render_synthetic_page(
    rows: Sequence[tuple[str, int, str, str, str, bool]],
    *,
    pool_title: str = "旅人限时招募",
    page_num: int = 1,
    total_pages: int = 2,
    uid: str = "990012345",
) -> tuple[Image.Image, list[OcrBox]]:
    """构造与国服 16:9 招募记录布局等比例的合成帧图像与对应 OCR 框集合。"""
    img = Image.new("RGB", (_W, _H), (36, 42, 66))
    draw = ImageDraw.Draw(img)

    # 白色主弹窗底板与深蓝表头栏
    draw.rectangle(
        (int(0.12 * _W), int(0.11 * _H), int(0.88 * _W), int(0.86 * _H)),
        fill=(250, 252, 253),
    )
    draw.rectangle(
        (int(0.14 * _W), int(0.32 * _H), int(0.86 * _W), int(0.37 * _H)),
        fill=(38, 60, 114),
    )

    boxes: list[OcrBox] = [
        OcrBox(0.16 * _W, 0.13 * _H, 0.24 * _W, 0.17 * _H, "招募记录", 0.99),
        OcrBox(0.22 * _W, 0.22 * _H, 0.32 * _W, 0.26 * _H, pool_title, 0.99),
        OcrBox(0.176 * _W, 0.33 * _H, 0.208 * _W, 0.365 * _H, "类型", 0.99),
        OcrBox(0.265 * _W, 0.33 * _H, 0.297 * _W, 0.365 * _H, "品级", 0.99),
        OcrBox(0.381 * _W, 0.33 * _H, 0.414 * _W, 0.365 * _H, "名字", 0.99),
        OcrBox(0.543 * _W, 0.33 * _H, 0.603 * _W, 0.365 * _H, "卡池名称", 0.99),
        OcrBox(0.750 * _W, 0.33 * _H, 0.781 * _W, 0.365 * _H, "时间", 0.99),
        OcrBox(0.476 * _W, 0.785 * _H, 0.520 * _W, 0.820 * _H, f"{page_num}/{total_pages}", 0.99),
        OcrBox(0.024 * _W, 0.972 * _H, 0.110 * _W, 0.996 * _H, f"UID:{uid}", 0.98),
    ]

    # 左右深蓝翻页按钮圆环 + 页码像素纹样（模拟真实画面页码变化）
    for bx in (0.442 * _W, 0.550 * _W):
        by = 0.802 * _H
        r = 14
        draw.ellipse((bx - r, by - r, bx + r, by + r), outline=(45, 65, 115), width=3)

    pag_x_base = int(0.480 * _W) + ((page_num - 1) % 7) * 5
    pag_y_base = int(0.794 * _H)
    draw.rectangle(
        (pag_x_base, pag_y_base, pag_x_base + 12, pag_y_base + 14),
        fill=(38, 60, 114),
    )

    table_span_x = (0.7655 - 0.1920) * _W
    star_norm_widths = {3: 0.071, 4: 0.094, 5: 0.119}

    for idx, (item_type_cn, rarity, name, banner, time_str, has_up) in enumerate(rows[:5]):
        yc = _ROW_YS[idx] * _H
        y0, y1 = int(yc - 0.032 * _H), int(yc + 0.032 * _H)
        bg = (247, 237, 212) if rarity == 5 else (239, 243, 244)
        draw.rectangle((int(0.145 * _W), y0, int(0.855 * _W), y1), fill=bg)

        # 绘制等比例金色星星块
        sw = star_norm_widths[rarity] * table_span_x
        scx = 0.281 * _W
        draw.rectangle(
            (int(scx - sw / 2), int(yc - 9), int(scx + sw / 2), int(yc + 9)),
            fill=(248, 206, 72),
        )

        # 在名字列绘制由物品名决定的文字模拟像素块（使同星级相邻页拥有真实字形像素差）
        name_seed = sum((i + 1) * ord(ch) for i, ch in enumerate(name)) % 29
        nx = int(0.376 * _W) + name_seed
        draw.rectangle((nx, int(yc - 8), nx + 24, int(yc + 8)), fill=(38, 60, 114))

        # 绘制红色 UP 角标
        if has_up:
            draw.rectangle(
                (int(0.148 * _W), int(yc - 24), int(0.172 * _W), int(yc - 8)),
                fill=(228, 62, 74),
            )
            boxes.append(
                OcrBox(0.148 * _W, yc - 24, 0.172 * _W, yc - 8, "UP", 0.94)
            )

        boxes.extend(
            [
                OcrBox(0.160 * _W, yc - 10, 0.205 * _W, yc + 10, item_type_cn, 0.99),
                OcrBox(0.380 * _W, yc - 10, 0.415 * _W, yc + 10, name, 0.98),
                OcrBox(0.515 * _W, yc - 10, 0.630 * _W, yc + 10, banner, 0.96),
                OcrBox(0.710 * _W, yc - 10, 0.824 * _W, yc + 10, time_str, 0.99),
            ]
        )

    return img, boxes


class _FakeOcrBackend:
    """按帧像素指纹返回预置 OCR 框，完整测试全图与表体裁剪两种坐标路径。"""

    def __init__(self, frame_boxes: list[tuple[np.ndarray, list[OcrBox]]]) -> None:
        self._frames = frame_boxes

    def recognize(self, image_rgb: np.ndarray) -> list[OcrBox]:
        h, w, _ = image_rgb.shape
        # 完整帧精确匹配
        if (w, h) == (_W, _H):
            for arr, boxes in self._frames:
                if np.array_equal(arr, image_rgb):
                    return list(boxes)
            return []

        # 表体裁剪路径：按精确像素相等匹配（避免全 3★ 相邻页整块均值差 < 0.5 互相混淆）
        for arr, boxes in self._frames:
            sample_patch = image_rgb[:12, :12]
            for y_off in range(int(0.35 * _H), int(0.38 * _H)):
                for x_off in range(int(0.11 * _W), int(0.14 * _W)):
                    if y_off + h > _H or x_off + w > _W:
                        continue
                    if not np.array_equal(
                        arr[y_off : y_off + 12, x_off : x_off + 12], sample_patch
                    ):
                        continue
                    sub = arr[y_off : y_off + h, x_off : x_off + w]
                    if np.array_equal(sub, image_rgb):
                        cropped: list[OcrBox] = []
                        for b in boxes:
                            if (
                                b.cx >= x_off
                                and b.cx <= x_off + w
                                and b.cy >= y_off
                                and b.cy <= y_off + h
                            ):
                                cropped.append(
                                    OcrBox(
                                        x0=b.x0 - x_off,
                                        y0=b.y0 - y_off,
                                        x1=b.x1 - x_off,
                                        y1=b.y1 - y_off,
                                        text=b.text,
                                        score=b.score,
                                    )
                                )
                        return cropped
        return []


class _FakeWindowController:
    """模拟多页翻页、提权状态、手动翻页监听与安全熔断。"""

    def __init__(
        self,
        pages: list[Image.Image],
        *,
        game_elevated: bool = False,
        self_elevated: bool = False,
        manual_flip_schedule: list[int] | None = None,
        escape_after_clicks: int | None = None,
        move_mouse_after_clicks: int | None = None,
        lose_focus_after_clicks: int | None = None,
        miss_click_on_calls: set[int] | None = None,
        jump_two_on_calls: set[int] | None = None,
    ) -> None:
        self._pages = pages
        self._idx = 0
        self._capture_calls = 0
        self._manual_schedule = manual_flip_schedule
        self._game_elevated = game_elevated
        self._self_elevated = self_elevated
        self.clicks = 0
        self._cursor = (500, 500)
        self._hwnd = 4242
        self._escape_after = escape_after_clicks
        self._move_after = move_mouse_after_clicks
        self._lose_focus_after = lose_focus_after_clicks
        self._miss_click_on_calls = set(miss_click_on_calls or ())
        self._jump_two_on_calls = set(jump_two_on_calls or ())

    def is_self_elevated(self) -> bool:
        return self._self_elevated

    def find_window(self) -> GameWindowInfo | None:
        return GameWindowInfo(
            hwnd=self._hwnd,
            pid=1234,
            process_name="xtlr.exe",
            title="星塔旅人",
            client_rect=(0, 0, _W, _H),
            is_elevated=self._game_elevated,
        )

    def activate_window(self, hwnd: int, *, settle_sec: float = 0.25) -> None:
        assert hwnd == self._hwnd

    def capture_client(self, hwnd: int) -> Image.Image:
        assert hwnd == self._hwnd
        if self._manual_schedule is not None:
            pos = min(self._capture_calls, len(self._manual_schedule) - 1)
            self._capture_calls += 1
            return self._pages[self._manual_schedule[pos]]
        return self._pages[self._idx]

    def click_normalized(self, hwnd: int, norm_x: float, norm_y: float) -> tuple[int, int]:
        self.clicks += 1
        if self.clicks not in self._miss_click_on_calls:
            if norm_x < 0.50:
                if self._idx > 0:
                    self._idx -= 1
            else:
                step = 2 if self.clicks in self._jump_two_on_calls else 1
                self._idx = min(len(self._pages) - 1, self._idx + step)
        self._cursor = (int(norm_x * _W), int(norm_y * _H))
        return self._cursor

    def get_cursor_pos(self) -> tuple[int, int]:
        if self._move_after is not None and self.clicks >= self._move_after:
            return (self._cursor[0] + 200, self._cursor[1] + 200)
        return self._cursor

    def get_foreground_hwnd(self) -> int:
        if self._lose_focus_after is not None and self.clicks >= self._lose_focus_after:
            return 9999
        return self._hwnd

    def is_escape_pressed(self) -> bool:
        return self._escape_after is not None and self.clicks >= self._escape_after


def test_ocr_text_helpers_and_safe_fuzzy_correction() -> None:
    config = ConfigLoader().load()

    assert map_pool_title_to_type("旅人限时招募") == PoolType.LIMITED_TREKKER
    assert map_pool_title_to_type("秘纹限时招募") == PoolType.LIMITED_DISC
    assert map_pool_title_to_type("旅人常驻招募") == PoolType.STANDARD_TREKKER
    assert map_pool_title_to_type("秘纹常驻招募") == PoolType.STANDARD_DISC
    assert map_pool_title_to_type("新手启程招募") == PoolType.BEGINNER

    assert parse_ocr_timestamp("2026/11/2804:28") == "2026-11-28 04:28:00"
    assert parse_ocr_timestamp("2026/11/28 04:25") == "2026-11-28 04:25:00"
    assert parse_ocr_timestamp("not-a-time") is None
    assert mask_uid_for_log("990012345") == "99***345"

    # 3+ 字纠错
    fixed3, changed3 = fuzzy_correct_item_name(
        "潋滟故池木", item_type=ItemType.DISC, rarity=5, score=0.88, config=config
    )
    assert fixed3 == "潋滟故池水" and changed3 is True

    # 2 字常见形近别字归一（朝露 -> 朝霭）与低置信度唯一共享字纠错（黯火 -> 黯灭）
    fixed2, changed2 = fuzzy_correct_item_name(
        "朝露", item_type=ItemType.DISC, rarity=3, score=0.63, config=config
    )
    assert fixed2 == "朝霭" and changed2 is True
    fixed2_fuzzy, changed2_fuzzy = fuzzy_correct_item_name(
        "黯火", item_type=ItemType.DISC, rarity=3, score=0.63, config=config
    )
    assert fixed2_fuzzy == "黯灭" and changed2_fuzzy is True

    # 1 字残缺唯一首字抢救（复现实机丢字「朝」->「朝霭」，多候选「星」保持原样）
    fixed1, changed1 = fuzzy_correct_item_name(
        "朝", item_type=ItemType.DISC, rarity=3, score=0.75, config=config
    )
    assert fixed1 == "朝霭" and changed1 is True
    ambiguous1, changed_amb = fuzzy_correct_item_name(
        "星", item_type=ItemType.DISC, rarity=3, score=0.75, config=config
    )
    assert ambiguous1 == "星" and changed_amb is False

    # 高置信度未收录新角色绝不误改
    new_char, changed_new = fuzzy_correct_item_name(
        "星铃", item_type=ItemType.TREKKER, rarity=5, score=0.99, config=config
    )
    assert new_char == "星铃" and changed_new is False
    new_char2, changed_new2 = fuzzy_correct_item_name(
        "夏风", item_type=ItemType.TREKKER, rarity=5, score=0.99, config=config
    )
    assert new_char2 == "夏风" and changed_new2 is False

    # OOV 缺字（嘭/菈/♥）+ CTC 叠字吞并 + 装饰符号变异 + 高置信度视觉形近字纠错
    oov_cases = [
        ("★~膨少女~★", ItemType.DISC, 4, 0.96, "★~嘭嘭少女~★"),
        ("★~膨膨少女~★", ItemType.DISC, 4, 0.97, "★~嘭嘭少女~★"),
        ("*～膨少女～*", ItemType.DISC, 4, 0.92, "★~嘭嘭少女~★"),
        ("膨少女", ItemType.DISC, 4, 0.90, "★~嘭嘭少女~★"),
        ("苔露", ItemType.TREKKER, 4, 0.93, "菈露"),
        ("拉露(圣夜)", ItemType.TREKKER, 5, 0.94, "圣夜菈露"),
        ("清扫时间DAYO", ItemType.DISC, 4, 0.98, "清扫时间DA♥YO"),
        ("清扫时间DADYO", ItemType.DISC, 4, 0.97, "清扫时间DA♥YO"),
        ("真相梦工厂", ItemType.DISC, 5, 0.99, "真相☆梦工厂"),
        ("空白”的序章", ItemType.DISC, 5, 0.94, "“空白”的序章"),
        ("尘沙(源初）", ItemType.TREKKER, 5, 0.91, "尘沙（源初）"),
        ("希翼", ItemType.DISC, 3, 0.98, "希冀"),
        ("罗惟春染岁朝新", ItemType.DISC, 5, 0.92, "罗帷春染岁朝新"),
    ]
    for raw, itype, rar, sc, expected in oov_cases:
        got, changed = fuzzy_correct_item_name(
            raw, item_type=itype, rarity=rar, score=sc, config=config
        )
        assert got == expected and changed is True

    # ConfigBundle.find_item 全半角标点兼容 & 时间戳 O/l 误识容错
    assert config.find_item("尘沙(源初）") is not None
    assert parse_ocr_timestamp("2026/l0/25 O2；16") == "2026-10-25 02:16:00"


def test_ocr_auto_paginate_and_incremental_early_stop() -> None:
    config = ConfigLoader().load()

    # Day 1：两页共 6 条记录，含 5★ UP、5★ 歪池、4★ UP 与跨页同分钟记录
    p1_img, p1_boxes = _render_synthetic_page(
        [
            ("旅人", 5, "优叶", "此去无垠，四海浪漫", "2026/11/2804:28", True),
            ("旅人", 5, "赤霞", "此去无垠，四海浪漫", "2026/11/2804:26", False),
            ("秘纹", 3, "情热", "此去无垠，四海浪漫", "2026/11/2804:25", False),
        ],
        page_num=1,
        total_pages=2,
    )
    p2_img, p2_boxes = _render_synthetic_page(
        [
            ("旅人", 4, "琥珀", "此去无垠，四海浪漫", "2026/11/2804:25", True),
            ("秘纹", 3, "吉光", "此去无垠，四海浪漫", "2026/11/2804:25", False),
            ("秘纹", 3, "粉梦", "此去无垠，四海浪漫", "2026/11/2804:25", False),
        ],
        page_num=2,
        total_pages=2,
    )

    backend = _FakeOcrBackend(
        [(np.asarray(p1_img), p1_boxes), (np.asarray(p2_img), p2_boxes)]
    )
    win_ctrl = _FakeWindowController([p1_img, p2_img])
    collector = OcrGachaCollector(
        config=config,
        auto_paginate=True,
        click_settle_sec=0.10,
        window_controller=win_ctrl,
        ocr_backend=backend,
    )
    payload_day1 = collector.collect()
    assert win_ctrl.clicks == 1
    assert payload_day1.source == RecordSource.OCR
    assert payload_day1.uid == "990012345"
    assert [r.item_name for r in payload_day1.items] == [
        "粉梦",
        "吉光",
        "琥珀",
        "情热",
        "赤霞",
        "优叶",
    ]
    # 校验 5★ UP / 歪池 / 4★ UP / 3★ 标记与跨页同分钟 seq_in_batch
    assert [r.seq_in_batch for r in payload_day1.items[:4]] == [0, 1, 2, 3]
    assert payload_day1.items[4].rarity == 5 and payload_day1.items[4].is_rate_up is False
    assert payload_day1.items[5].rarity == 5 and payload_day1.items[5].is_rate_up is True
    assert payload_day1.items[2].rarity == 4 and payload_day1.items[2].is_rate_up is True
    assert payload_day1.items[0].rarity == 3 and payload_day1.items[0].is_rate_up is None

    with Database(":memory:") as db:
        res1 = persist_collected_payload(db=db, config=config, payload=payload_day1)
        assert res1.inserted == 6

        # Day 2：新增 2 抽（其中 1 抽与旧库最新记录「优叶」落在同一分钟 04:28！）
        existing_desc = [
            (r.pulled_at, r.item_name, r.rarity, r.seq_in_batch)
            for r in db.list_records(
                RecordFilter(
                    account_id=res1.account.id, pool_type=PoolType.LIMITED_TREKKER
                ),
                ascending=False,
            )
        ]
        day2_p1_img, day2_p1_boxes = _render_synthetic_page(
            [
                ("秘纹", 3, "归途", "此去无垠，四海浪漫", "2026/12/0400:10", False),
                ("秘纹", 3, "泡沫", "此去无垠，四海浪漫", "2026/11/2804:28", False),
                ("旅人", 5, "优叶", "此去无垠，四海浪漫", "2026/11/2804:28", True),
                ("旅人", 5, "赤霞", "此去无垠，四海浪漫", "2026/11/2804:26", False),
                ("秘纹", 3, "情热", "此去无垠，四海浪漫", "2026/11/2804:25", False),
            ],
            page_num=1,
            total_pages=3,
        )
        backend2 = _FakeOcrBackend([(np.asarray(day2_p1_img), day2_p1_boxes)])
        win_ctrl2 = _FakeWindowController([day2_p1_img, p2_img])
        collector2 = OcrGachaCollector(
            config=config,
            auto_paginate=True,
            incremental=True,
            existing_recent_by_uid={"990012345": {PoolType.LIMITED_TREKKER: existing_desc}},
            click_settle_sec=0.10,
            window_controller=win_ctrl2,
            ocr_backend=backend2,
        )
        payload_day2 = collector2.collect()
        # 第 1 页直接命中历史锚点并早停，零多余翻页点击！
        assert win_ctrl2.clicks == 0
        assert PoolType.LIMITED_TREKKER in payload_day2.early_stopped_pools
        assert [r.item_name for r in payload_day2.items] == ["泡沫", "归途"]
        # 同分钟 04:28 的新记录 seq_in_batch 自动接续在优叶 (seq=0) 之后 -> seq=1
        assert payload_day2.items[0].seq_in_batch == 1

        res2 = persist_collected_payload(db=db, config=config, payload=payload_day2)
        assert res2.inserted == 2
        assert res2.skipped_duplicates == 0
        assert db.count_records(res1.account.id) == 8


def test_ocr_safety_failsafes_and_screenshot_batch_sorting(tmp_path: Path) -> None:
    config = ConfigLoader().load()
    p1_img, p1_boxes = _render_synthetic_page(
        [("旅人", 5, "优叶", "此去无垠，四海浪漫", "2026/11/2804:28", True)],
        page_num=1,
        total_pages=3,
    )
    p2_img, p2_boxes = _render_synthetic_page(
        [("秘纹", 3, "粉梦", "此去无垠，四海浪漫", "2026/11/2804:25", False)],
        page_num=2,
        total_pages=3,
    )
    backend = _FakeOcrBackend(
        [(np.asarray(p1_img), p1_boxes), (np.asarray(p2_img), p2_boxes)]
    )

    # 1. Esc 键熔断
    with pytest.raises(SyncCancelledError, match="Esc"):
        OcrGachaCollector(
            config=config,
            auto_paginate=True,
            click_settle_sec=0.10,
            window_controller=_FakeWindowController([p1_img, p2_img], escape_after_clicks=1),
            ocr_backend=backend,
        ).collect()

    # 2. 手动移动鼠标熔断
    with pytest.raises(SyncCancelledError, match="移动鼠标"):
        OcrGachaCollector(
            config=config,
            auto_paginate=True,
            click_settle_sec=0.10,
            window_controller=_FakeWindowController(
                [p1_img, p2_img], move_mouse_after_clicks=1
            ),
            ocr_backend=backend,
        ).collect()

    # 3. 失焦熔断
    with pytest.raises(SyncCancelledError, match="失去焦点"):
        OcrGachaCollector(
            config=config,
            auto_paginate=True,
            click_settle_sec=0.10,
            window_controller=_FakeWindowController(
                [p1_img, p2_img], lose_focus_after_clicks=1
            ),
            ocr_backend=backend,
        ).collect()

    # 4. 批量截图导入：故意倒序传入第 2 页 + 第 1 页 + 重复第 1 页，验证自动按页码排序并去重
    f1 = tmp_path / "shot_p1.png"
    f2 = tmp_path / "shot_p2.png"
    p1_img.save(f1)
    p2_img.save(f2)
    payload = import_gacha_screenshots([f2, f1, f1], config=config, ocr_backend=backend)
    assert [r.item_name for r in payload.items] == ["粉梦", "优叶"]

    # 5. 验证单页解析与 find_incremental_overlap 边界行为
    parsed = parse_gacha_page_image(p1_img, config=config, backend=backend)
    assert parsed.current_page == 1 and parsed.total_pages == 3
    assert (
        find_incremental_overlap(
            [
                ParsedGachaRow(
                    item_type=ItemType.TREKKER,
                    rarity=5,
                    item_name="优叶",
                    raw_item_name="优叶",
                    name_score=0.99,
                    banner_name="此去无垠，四海浪漫",
                    pulled_at="2026-11-28 04:28:00",
                    has_up_badge=True,
                )
            ],
            [("2026-11-28 04:28:00", "优叶", 5, 0)],
        )
        is not None
    )


def test_ocr_uipi_preflight_and_manual_flip_watch_mode() -> None:
    """验证管理员游戏 UIPI 预警拦截，以及免管理员「手动翻页监听连扫」自动抓拍与末页结束。"""
    from stella_gacha.collectors.base import CollectorError

    config = ConfigLoader().load()
    p1_img, p1_boxes = _render_synthetic_page(
        [("旅人", 5, "优叶", "此去无垠，四海浪漫", "2026/11/2804:28", True)],
        page_num=1,
        total_pages=2,
    )
    p2_img, p2_boxes = _render_synthetic_page(
        [("秘纹", 3, "粉梦", "此去无垠，四海浪漫", "2026/11/2804:25", False)],
        page_num=2,
        total_pages=2,
    )
    backend = _FakeOcrBackend(
        [(np.asarray(p1_img), p1_boxes), (np.asarray(p2_img), p2_boxes)]
    )

    # 1. 游戏以管理员权限运行 + 分析仪普通权限 -> 自动翻页直接给出 UIPI 明确报错且不发任何点击
    uipi_ctrl = _FakeWindowController(
        [p1_img, p2_img], game_elevated=True, self_elevated=False
    )
    with pytest.raises(CollectorError, match="UIPI"):
        OcrGachaCollector(
            config=config,
            auto_paginate=True,
            window_controller=uipi_ctrl,
            ocr_backend=backend,
        ).collect()
    assert uipi_ctrl.clicks == 0

    # 2. 同样在普通权限下启用「手动翻页监听连扫」-> 零点击自动捕获用户手动翻过的全部页面
    watch_ctrl = _FakeWindowController(
        [p1_img, p2_img],
        game_elevated=True,
        self_elevated=False,
        manual_flip_schedule=[0, 0, 1, 1, 1],
    )
    payload = OcrGachaCollector(
        config=config,
        watch_manual_flip=True,
        watch_poll_sec=0.01,
        window_controller=watch_ctrl,
        ocr_backend=backend,
    ).collect()
    assert watch_ctrl.clicks == 0
    assert [r.item_name for r in payload.items] == ["粉梦", "优叶"]
    assert "手动翻页监听 OCR" in payload.masked_source_hint


def test_win32_64bit_elevation_prototype_no_invalid_handle() -> None:
    """回归验证 64 位 Windows 下 OpenProcessToken(GetCurrentProcess()) 不会截断 HANDLE。"""
    import ctypes
    import sys
    from ctypes import wintypes

    from stella_gacha.collectors.window_capture import (
        _configure_win32_prototypes,
        is_current_process_elevated,
    )

    if sys.platform != "win32":
        return

    _, kernel32, advapi32, _ = _configure_win32_prototypes()
    tok = wintypes.HANDLE()
    ok = advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(tok))
    assert bool(ok) is True
    kernel32.CloseHandle(tok)
    assert isinstance(is_current_process_elevated(), bool)


def test_collector_ui_ocr_controls_and_history_label(
    qtbot: Any,
    tmp_path: Path,
) -> None:
    paths = get_app_paths(data_dir=tmp_path / "data")
    state = AppState(paths=paths, simulations=2_000)
    window = MainWindow(state)
    qtbot.addWidget(window)

    collector = window.collector_page
    window.navigate_to("collector")
    assert collector.ocr_auto_btn.isEnabled() is True
    assert collector.ocr_watch_btn.isEnabled() is True
    assert collector.ocr_single_btn.isEnabled() is True
    assert collector.ocr_files_btn.isEnabled() is True
    assert collector.ocr_finish_btn.isEnabled() is False
    assert collector.ocr_max_pages_spin.value() == 250

    # 模拟 OCR 识别完成后通过回调持久化，并验证历史页展示「画面识别」来源标签
    p1_img, p1_boxes = _render_synthetic_page(
        [
            ("旅人", 5, "优叶", "此去无垠，四海浪漫", "2026/11/2804:28", True),
            ("秘纹", 3, "归途", "此去无垠，四海浪漫", "2026/11/2804:26", False),
        ],
        page_num=1,
        total_pages=1,
    )
    shot = tmp_path / "ui_shot.png"
    p1_img.save(shot)
    backend = _FakeOcrBackend([(np.asarray(p1_img), p1_boxes)])
    payload = import_gacha_screenshots([shot], config=state.config, ocr_backend=backend)

    collector._on_ocr_finished(payload)
    assert state.current_stats.total_pulls == 2
    assert state.current_account.uid == "990012345"

    window.navigate_to("history")
    assert window.history_page.table.rowCount() == 2
    source_cell = window.history_page.table.item(0, 7)
    assert source_cell is not None and source_cell.text() == "画面识别"

    window.close()


def test_ocr_name_parenthesis_preservation_and_cn_dict() -> None:
    """验证形态括号不被误裁、实机新角色/秘纹可正确归一且未来新形态保留完整括号。"""
    config = ConfigLoader().load()

    fixed_noya, _ = fuzzy_correct_item_name(
        "尘沙 (源初)", item_type=ItemType.TREKKER, rarity=5, score=0.98, config=config
    )
    assert fixed_noya == "尘沙（源初）"

    fixed_willow, _ = fuzzy_correct_item_name(
        "薇洛 (盛夏)", item_type=ItemType.TREKKER, rarity=5, score=0.98, config=config
    )
    assert fixed_willow == "薇洛（盛夏）"

    fixed_laru, changed_laru = fuzzy_correct_item_name(
        "拉露", item_type=ItemType.TREKKER, rarity=4, score=0.92, config=config
    )
    assert fixed_laru == "菈露" and changed_laru is True

    # 未知新版本形态角色保留末尾括号，不被边界正则截断
    future_form, changed_future = fuzzy_correct_item_name(
        "星铃（新春）", item_type=ItemType.TREKKER, rarity=5, score=0.99, config=config
    )
    assert future_form == "星铃（新春）" and changed_future is False


def test_ocr_auto_paginate_all_3star_retry_and_skip_recovery() -> None:
    """回归验证：相邻全 3★ 同分钟页面稳健检翻、丢击自动补点、跳页自动 `<` 回退补扫。"""
    config = ConfigLoader().load()

    # 连续 3 页全部是同分钟 3★ 秘纹（零 5★ 底纹、零星级宽度差），专治低信噪比翻页检测漏检
    p1_img, p1_boxes = _render_synthetic_page(
        [
            ("秘纹", 3, "乘风", "此去无垠，四海浪漫", "2026/11/2804:25", False),
            ("秘纹", 3, "喧哗", "此去无垠，四海浪漫", "2026/11/2804:25", False),
        ],
        page_num=1,
        total_pages=3,
    )
    p2_img, p2_boxes = _render_synthetic_page(
        [
            ("秘纹", 3, "希冀", "此去无垠，四海浪漫", "2026/11/2804:25", False),
            ("秘纹", 3, "晚霞", "此去无垠，四海浪漫", "2026/11/2804:25", False),
        ],
        page_num=2,
        total_pages=3,
    )
    p3_img, p3_boxes = _render_synthetic_page(
        [
            ("秘纹", 3, "盛宴", "此去无垠，四海浪漫", "2026/11/2804:25", False),
            ("秘纹", 3, "孤烟", "此去无垠，四海浪漫", "2026/11/2804:25", False),
        ],
        page_num=3,
        total_pages=3,
    )

    backend = _FakeOcrBackend(
        [
            (np.asarray(p1_img), p1_boxes),
            (np.asarray(p2_img), p2_boxes),
            (np.asarray(p3_img), p3_boxes),
        ]
    )

    # 1. 第 1 次点击丢失（画面不动）-> 自动补点后顺畅翻完 3 页
    retry_ctrl = _FakeWindowController([p1_img, p2_img, p3_img], miss_click_on_calls={1})
    payload_retry = OcrGachaCollector(
        config=config,
        auto_paginate=True,
        incremental=False,
        click_settle_sec=0.10,
        page_turn_timeout_sec=1.0,
        window_controller=retry_ctrl,
        ocr_backend=backend,
    ).collect()
    assert retry_ctrl.clicks == 3
    assert [r.item_name for r in payload_retry.items] == [
        "孤烟",
        "盛宴",
        "晚霞",
        "希冀",
        "喧哗",
        "乘风",
    ]
    assert [r.seq_in_batch for r in payload_retry.items] == [0, 1, 2, 3, 4, 5]
    assert payload_retry.ocr_reconcile_windows[PoolType.LIMITED_TREKKER][2:] == (True, True)

    # 2. 第 1 次点击误跳 2 页（1 -> 3）-> 自动回点 `<` 补扫第 2 页后再扫第 3 页，最终按页码有序输出
    skip_ctrl = _FakeWindowController([p1_img, p2_img, p3_img], jump_two_on_calls={1})
    payload_skip = OcrGachaCollector(
        config=config,
        auto_paginate=True,
        incremental=False,
        click_settle_sec=0.10,
        page_turn_timeout_sec=1.0,
        window_controller=skip_ctrl,
        ocr_backend=backend,
    ).collect()
    assert [r.item_name for r in payload_skip.items] == [
        "孤烟",
        "盛宴",
        "晚霞",
        "希冀",
        "喧哗",
        "乘风",
    ]
    assert payload_skip.ocr_reconcile_windows[PoolType.LIMITED_TREKKER][2:] == (True, True)


def test_sqlite_ocr_dedup_partial_overlap_and_auto_heal() -> None:
    """回归验证：单页/分段重叠扫描零重复、同分钟同名多抽不误删、全量重扫自动自愈历史脏重复。"""
    config = ConfigLoader().load()

    def _raw(name: str, rarity: int, pulled_at: str, seq: int) -> RawPullRecord:
        return RawPullRecord(
            pool_type=PoolType.LIMITED_TREKKER,
            banner_id="此去无垠，四海浪漫",
            item_name=name,
            item_type=ItemType.TREKKER if rarity >= 4 else ItemType.DISC,
            rarity=rarity,
            is_rate_up=True if rarity >= 4 else None,
            pulled_at=pulled_at,
            seq_in_batch=seq,
        )

    p1_payload = CollectedPayload(
        uid="990012345",
        region=Region.CN,
        source=RecordSource.OCR,
        items=[
            _raw("情热", 3, "2026-11-28 04:25:00", 0),
            _raw("泡沫", 3, "2026-11-28 04:26:00", 0),
            _raw("黯灭", 3, "2026-11-28 04:26:00", 1),
            _raw("归途", 3, "2026-11-28 04:26:00", 2),
            _raw("优叶", 5, "2026-11-28 04:28:00", 0),
        ],
        ocr_reconcile_windows={
            PoolType.LIMITED_TREKKER: (
                "2026-11-28 04:25:00",
                "2026-11-28 04:28:00",
                True,
                False,
            )
        },
    )
    p2_payload = CollectedPayload(
        uid="990012345",
        region=Region.CN,
        source=RecordSource.OCR,
        items=[
            _raw("粉梦", 3, "2026-11-28 04:25:00", 0),
            _raw("吉光", 3, "2026-11-28 04:25:00", 1),
            _raw("琥珀", 4, "2026-11-28 04:25:00", 2),
            _raw("朝霭", 3, "2026-11-28 04:25:00", 3),
            _raw("和煦", 3, "2026-11-28 04:25:00", 4),
        ],
        ocr_reconcile_windows={
            PoolType.LIMITED_TREKKER: (
                "2026-11-28 04:25:00",
                "2026-11-28 04:25:00",
                False,
                False,
            )
        },
    )

    with Database(":memory:") as db:
        # 1. 第 1 页扫描两次 -> 第 2 次零重复
        r1 = persist_collected_payload(db=db, config=config, payload=p1_payload)
        assert r1.inserted == 5 and r1.skipped_duplicates == 0
        r1_dup = persist_collected_payload(db=db, config=config, payload=p1_payload)
        assert r1_dup.inserted == 0 and r1_dup.skipped_duplicates == 5
        assert db.count_records(r1.account.id) == 5

        # 2. 继续单扫第 2 页 -> 同分钟 04:25 自动拼接重排为 seq=0..5，再扫第 1 页依然零重复
        r2 = persist_collected_payload(db=db, config=config, payload=p2_payload)
        assert r2.inserted == 5 and r2.skipped_duplicates == 0
        assert db.count_records(r1.account.id) == 10
        r1_again = persist_collected_payload(db=db, config=config, payload=p1_payload)
        assert r1_again.inserted == 0 and r1_again.skipped_duplicates == 5
        recs_0425 = db.list_records_by_time_range(
            r1.account.id,
            PoolType.LIMITED_TREKKER,
            start_at="2026-11-28 04:25:00",
            end_at="2026-11-28 04:25:00",
            source=RecordSource.OCR,
        )
        assert [(r.seq_in_batch, r.item_name) for r in recs_0425] == [
            (0, "粉梦"),
            (1, "吉光"),
            (2, "琥珀"),
            (3, "朝霭"),
            (4, "和煦"),
            (5, "情热"),
        ]

        # 3. 同分钟两抽同名 3★（黯灭, 黯灭）完整保留且复扫零新增
        same_item_payload = CollectedPayload(
            uid="990012345",
            region=Region.CN,
            source=RecordSource.OCR,
            items=[
                _raw("黯灭", 3, "2026-11-28 04:24:00", 0),
                _raw("黯灭", 3, "2026-11-28 04:24:00", 1),
            ],
            ocr_reconcile_windows={
                PoolType.LIMITED_TREKKER: (
                    "2026-11-28 04:24:00",
                    "2026-11-28 04:24:00",
                    False,
                    True,
                )
            },
        )
        r3 = persist_collected_payload(db=db, config=config, payload=same_item_payload)
        assert r3.inserted == 2
        r3_dup = persist_collected_payload(db=db, config=config, payload=same_item_payload)
        assert r3_dup.inserted == 0 and r3_dup.skipped_duplicates == 2

    # 4. 模拟旧版脏重复 SQLite（seq=0 冲突与重复 情热）+ 超 6 个月远古历史 -> 全量自愈且不伤旧史
    with Database(":memory:") as db:
        acc = db.get_or_create_account(
            AccountCreate(uid="990012345", nickname="旅人 2345", region=Region.CN)
        )
        legacy_rows = [
            ("2025-10-01 12:00:00", 0, "千都世", ItemType.TREKKER, 5),  # > 6 个月历史，必须保留！
            ("2026-11-28 04:25:00", 0, "情热", ItemType.DISC, 3),  # 脏数据：与粉梦同占 seq=0
            ("2026-11-28 04:25:00", 0, "粉梦", ItemType.DISC, 3),
            ("2026-11-28 04:25:00", 1, "吉光", ItemType.DISC, 3),
            ("2026-11-28 04:25:00", 5, "情热", ItemType.DISC, 3),  # 脏重复：情热出现两次
        ]
        db.insert_records(
            [
                GachaRecordCreate(
                    account_id=acc.id,
                    pool_type=PoolType.LIMITED_TREKKER,
                    item_name=name,
                    item_type=itype,
                    rarity=rar,
                    pulled_at=ts,
                    seq_in_batch=seq,
                    source=RecordSource.OCR,
                    record_hash=compute_record_hash(
                        account_id=acc.id,
                        pool_type=PoolType.LIMITED_TREKKER,
                        pulled_at=ts,
                        seq_in_batch=seq,
                        item_name=name,
                        rarity=rar,
                    ),
                )
                for ts, seq, name, itype, rar in legacy_rows
            ]
        )
        assert db.count_records(acc.id) == 5

        full_clean = CollectedPayload(
            uid="990012345",
            region=Region.CN,
            source=RecordSource.OCR,
            items=[
                _raw("粉梦", 3, "2026-11-28 04:25:00", 0),
                _raw("吉光", 3, "2026-11-28 04:25:00", 1),
                _raw("情热", 3, "2026-11-28 04:25:00", 2),
                _raw("优叶", 5, "2026-11-28 04:28:00", 0),
            ],
            ocr_reconcile_windows={
                PoolType.LIMITED_TREKKER: (
                    "2026-11-28 04:25:00",
                    "2026-11-28 04:28:00",
                    True,
                    True,
                )
            },
        )
        healed = persist_collected_payload(db=db, config=config, payload=full_clean)
        assert healed.inserted == 1  # 优叶为唯一真正新增，粉梦/吉光/情热计为已有交集
        assert healed.skipped_duplicates == 3

        all_recs = db.list_records(
            RecordFilter(account_id=acc.id, pool_type=PoolType.LIMITED_TREKKER),
            ascending=True,
        )
        assert [(r.pulled_at, r.seq_in_batch, r.item_name) for r in all_recs] == [
            ("2025-10-01 12:00:00", 0, "千都世"),
            ("2026-11-28 04:25:00", 0, "粉梦"),
            ("2026-11-28 04:25:00", 1, "吉光"),
            ("2026-11-28 04:25:00", 2, "情热"),
            ("2026-11-28 04:28:00", 0, "优叶"),
        ]
