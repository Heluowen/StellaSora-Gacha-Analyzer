"""历史记录页面：多条件筛选、手工补录、UP 校对与异常记录删除。"""

from __future__ import annotations

from datetime import datetime
from html import escape as html_escape

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
)

from stella_gacha.models.schema import (
    TIMESTAMP_FORMAT,
    GachaRecord,
    GachaRecordCreate,
    ItemType,
    PoolType,
    RecordFilter,
    RecordSource,
    validate_timestamp_str,
)
from stella_gacha.ui.state import AppState

HISTORY_PAGE_SIZE = 200

SOURCE_LABELS: dict[RecordSource, str] = {
    RecordSource.OCR: "画面识别",
    RecordSource.IMPORT: "档案导入",
    RecordSource.MANUAL: "手工补录",
}

ITEM_TYPE_LABELS: dict[ItemType, str] = {
    ItemType.TREKKER: "旅人",
    ItemType.DISC: "秘纹",
    ItemType.UNKNOWN: "未知",
}


class ManualRecordDialog(MessageBoxBase):
    """手工补录单条抽卡记录弹窗。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.title_lbl = SubtitleLabel("补录记录", self)
        self.viewLayout.addWidget(self.title_lbl)

        self.pool_combo = ComboBox(self)
        for pt in PoolType:
            self.pool_combo.addItem(state.config.rules.pools[pt].display_name, userData=pt)
        self.viewLayout.addWidget(BodyLabel("卡池", self))
        self.viewLayout.addWidget(self.pool_combo)

        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText("旅人或秘纹名称")
        self.viewLayout.addWidget(BodyLabel("名称", self))
        self.viewLayout.addWidget(self.name_edit)

        row = QHBoxLayout()
        self.rarity_combo = ComboBox(self)
        for star in (5, 4, 3):
            self.rarity_combo.addItem(f"{star}★", userData=star)
        self.type_combo = ComboBox(self)
        self.type_combo.addItem("自动", userData=ItemType.UNKNOWN)
        self.type_combo.addItem("旅人", userData=ItemType.TREKKER)
        self.type_combo.addItem("秘纹", userData=ItemType.DISC)
        row.addWidget(self.rarity_combo)
        row.addWidget(self.type_combo)
        self.viewLayout.addLayout(row)

        self.time_edit = LineEdit(self)
        self.time_edit.setText(datetime.now().strftime(TIMESTAMP_FORMAT))
        self.viewLayout.addWidget(BodyLabel("时间", self))
        self.viewLayout.addWidget(self.time_edit)

        self.yesButton.setText("确定")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(380)


class HistoryInterface(QWidget):
    """抽卡历史检索与校对页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._displayed: list[GachaRecord] = []
        self._current_page = 1
        self._total_pages = 1
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._on_filter_changed)
        self.setObjectName("history_interface")

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.addWidget(TitleLabel("历史记录", self))
        head.addStretch(1)
        self.count_lbl = CaptionLabel("0 条", self)
        head.addWidget(self.count_lbl)

        self.add_btn = PrimaryPushButton(FluentIcon.ADD, "补录", self)
        self.add_btn.clicked.connect(self._on_add_manual)
        head.addWidget(self.add_btn)
        root.addLayout(head)

        filter_card = CardWidget(self)
        f_row = QHBoxLayout(filter_card)
        f_row.setContentsMargins(14, 10, 14, 10)
        f_row.setSpacing(10)

        self.pool_filter = ComboBox(filter_card)
        self.pool_filter.addItem("全部卡池", userData=None)
        for pt in PoolType:
            self.pool_filter.addItem(
                state.config.rules.pools[pt].display_name, userData=pt
            )
        self.pool_filter.currentIndexChanged.connect(self._on_filter_changed)
        f_row.addWidget(self.pool_filter)

        self.rarity_filter = ComboBox(filter_card)
        self.rarity_filter.addItem("全部星级", userData=None)
        self.rarity_filter.addItem("5★", userData=5)
        self.rarity_filter.addItem("4★", userData=4)
        self.rarity_filter.addItem("3★", userData=3)
        self.rarity_filter.currentIndexChanged.connect(self._on_filter_changed)
        f_row.addWidget(self.rarity_filter)

        self.search_edit = SearchLineEdit(filter_card)
        self.search_edit.setPlaceholderText("搜索名称…")
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        f_row.addWidget(self.search_edit, stretch=1)

        self.toggle_up_btn = PushButton(FluentIcon.TAG, "切换 UP", filter_card)
        self.toggle_up_btn.clicked.connect(self._on_toggle_selected_rate_up)
        f_row.addWidget(self.toggle_up_btn)

        self.delete_btn = PushButton(FluentIcon.DELETE, "删除", filter_card)
        self.delete_btn.clicked.connect(self._on_delete_selected)
        f_row.addWidget(self.delete_btn)
        root.addWidget(filter_card)

        self.table = TableWidget(self)
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["时间", "卡池", "名称", "类型", "星级", "UP", "来源"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col in (3, 4, 5, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.table, stretch=1)

        pager_row = QHBoxLayout()
        pager_row.setSpacing(10)
        self.prev_page_btn = PushButton("上一页", self)
        self.prev_page_btn.clicked.connect(self._on_prev_page)
        self.page_info_lbl = CaptionLabel("1 / 1", self)
        self.next_page_btn = PushButton("下一页", self)
        self.next_page_btn.clicked.connect(self._on_next_page)
        pager_row.addStretch(1)
        pager_row.addWidget(self.prev_page_btn)
        pager_row.addWidget(self.page_info_lbl)
        pager_row.addWidget(self.next_page_btn)
        root.addLayout(pager_row)

        self.state.data_changed.connect(self.refresh)
        self.refresh()

    def _on_filter_changed(self) -> None:
        self._current_page = 1
        self.refresh()

    def _on_prev_page(self) -> None:
        if self._current_page > 1:
            self._current_page -= 1
            self.refresh()

    def _on_next_page(self) -> None:
        if self._current_page < self._total_pages:
            self._current_page += 1
            self.refresh()

    def refresh(self) -> None:
        pool_val = self.pool_filter.currentData()
        rarity_val = self.rarity_filter.currentData()
        keyword = self.search_edit.text().strip() or None

        base_filter = RecordFilter(
            account_id=self.state.current_account.id,
            pool_type=pool_val if isinstance(pool_val, PoolType) else None,
            rarity=rarity_val if isinstance(rarity_val, int) else None,
            keyword=keyword,
        )
        total = self.state.db.count_records_filtered(base_filter)
        self._total_pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
        self._current_page = max(1, min(self._current_page, self._total_pages))

        page_filter = base_filter.model_copy(
            update={
                "limit": HISTORY_PAGE_SIZE,
                "offset": (self._current_page - 1) * HISTORY_PAGE_SIZE,
            }
        )
        records = self.state.db.list_records(page_filter, ascending=False)
        self._displayed = records
        self.count_lbl.setText(f"{total:,} 条")
        self.page_info_lbl.setText(f"{self._current_page} / {self._total_pages}")
        self.prev_page_btn.setEnabled(self._current_page > 1)
        self.next_page_btn.setEnabled(self._current_page < self._total_pages)

        self.table.setRowCount(len(records))
        for row_idx, rec in enumerate(records):
            pool_name = self.state.config.rules.pools[rec.pool_type].display_name
            up_text = "-" if rec.is_rate_up is None else ("UP" if rec.is_rate_up else "歪")
            vals = [
                rec.pulled_at,
                pool_name,
                rec.item_name,
                ITEM_TYPE_LABELS[rec.item_type],
                f"{rec.rarity}★",
                up_text,
                SOURCE_LABELS[rec.source],
            ]
            for col_idx, txt in enumerate(vals):
                item = QTableWidgetItem(txt)
                if rec.rarity == 5:
                    item.setForeground(QColor("#F59E0B"))
                elif rec.rarity == 4:
                    item.setForeground(QColor("#A78BFA"))
                self.table.setItem(row_idx, col_idx, item)

    def _selected_record(self) -> GachaRecord | None:
        row = int(self.table.currentRow())
        if 0 <= row < len(self._displayed):
            return self._displayed[row]
        return None

    def _on_add_manual(self) -> None:
        dlg = ManualRecordDialog(self.state, self.window())
        if not dlg.exec():
            return
        try:
            pool_type = dlg.pool_combo.currentData()
            assert isinstance(pool_type, PoolType)
            item_name = dlg.name_edit.text().strip()
            rarity = int(dlg.rarity_combo.currentData())
            item_type = dlg.type_combo.currentData()
            assert isinstance(item_type, ItemType)
            pulled_at = validate_timestamp_str(dlg.time_edit.text().strip())

            dict_item = self.state.config.find_item(item_name)
            if dict_item is not None:
                item_name = dict_item.name
                if item_type == ItemType.UNKNOWN:
                    item_type = dict_item.item_type
            elif item_type == ItemType.UNKNOWN:
                item_type = self.state.config.rules.pools[pool_type].item_category

            banner = self.state.config.match_banner(pool_type, pulled_at, item_name=item_name)
            banner_id = banner.banner_id if banner is not None else None
            is_up = self.state.config.resolve_is_rate_up(
                pool_type=pool_type,
                banner_id=banner_id,
                item_name=item_name,
                rarity=rarity,
            )

            existing_same_sec = [
                r
                for r in self.state.current_records
                if r.pool_type == pool_type and r.pulled_at == pulled_at
            ]
            next_seq = max((r.seq_in_batch for r in existing_same_sec), default=-1) + 1

            rec = GachaRecordCreate(
                account_id=self.state.current_account.id,
                pool_type=pool_type,
                banner_id=banner_id,
                item_name=item_name,
                item_type=item_type,
                rarity=rarity,
                is_rate_up=is_up,
                pulled_at=pulled_at,
                seq_in_batch=next_seq,
                source=RecordSource.MANUAL,
            )
            res = self.state.db.insert_records([rec])
            if res.inserted == 0:
                InfoBar.warning(
                    title="记录已存在",
                    content="",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=2500,
                    parent=self.window(),
                )
                return
            self.state.refresh_data(record_snapshot=True)
            InfoBar.success(
                title="补录成功",
                content=html_escape(f"{rarity}★ {item_name}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="补录失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_toggle_selected_rate_up(self) -> None:
        rec = self._selected_record()
        if rec is None:
            InfoBar.warning(
                title="请先选择记录",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
            return
        pool_rule = self.state.config.rules.pools[rec.pool_type]
        if pool_rule.rate_up_share_5star is None or rec.rarity < 4:
            InfoBar.warning(
                title="无法切换 UP",
                content="仅限定池 4★/5★ 支持",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
            return
        next_state = rec.is_rate_up is not True
        try:
            self.state.db.update_record(rec.id, is_rate_up=next_state, update_is_rate_up=True)
            self.state.refresh_data()
            InfoBar.success(
                title="已更新 UP 状态",
                content=html_escape(f"{rec.item_name} → {'UP' if next_state else '歪'}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="更新失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_delete_selected(self) -> None:
        rec = self._selected_record()
        if rec is None:
            return
        confirm = MessageBox(
            "删除记录",
            html_escape(f"删除 {rec.pulled_at} 的 {rec.rarity}★「{rec.item_name}」？"),
            self.window(),
        )
        if confirm.exec():
            self.state.db.delete_record(rec.id)
            self.state.refresh_data()
            InfoBar.success(
                title="已删除",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
