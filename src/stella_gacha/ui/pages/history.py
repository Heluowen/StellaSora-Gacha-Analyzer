"""历史记录页面：多条件筛选、手工补录、多选勾选与批量修改/UP校对/删除。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape as html_escape

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCompleter,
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
    CheckBox,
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
from stella_gacha.ui.widgets.item_avatar import get_item_avatar_icon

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
        self.name_edit.setPlaceholderText("旅人或秘纹名称（支持输入关键字联想）")
        completer = QCompleter([it.name for it in state.config.items.items], self.name_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.name_edit.setCompleter(completer)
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


class BatchEditDialog(MessageBoxBase):
    """批量修改已选抽卡记录弹窗（仅应用勾选字段）。"""

    def __init__(self, state: AppState, count: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.title_lbl = SubtitleLabel(f"批量修改（共 {count} 条）", self)
        self.viewLayout.addWidget(self.title_lbl)

        tip = CaptionLabel(
            "仅勾选需要统一修改的项目；更改卡池时自动重配期数，常驻/新手池与 3★ 自动清空 UP。",
            self,
        )
        tip.setWordWrap(True)
        self.viewLayout.addWidget(tip)

        # 1. 卡池
        r_pool = QHBoxLayout()
        self.chk_pool = CheckBox("修改卡池", self)
        self.pool_combo = ComboBox(self)
        for pt in PoolType:
            self.pool_combo.addItem(state.config.rules.pools[pt].display_name, userData=pt)
        self.pool_combo.setEnabled(False)
        self.chk_pool.toggled.connect(self.pool_combo.setEnabled)
        r_pool.addWidget(self.chk_pool)
        r_pool.addWidget(self.pool_combo, stretch=1)
        self.viewLayout.addLayout(r_pool)

        # 2. UP 状态
        r_up = QHBoxLayout()
        self.chk_up = CheckBox("修改 UP", self)
        self.up_combo = ComboBox(self)
        self.up_combo.addItem("设为 UP", userData=True)
        self.up_combo.addItem("设为歪", userData=False)
        self.up_combo.addItem("清空 (-)", userData=None)
        self.up_combo.setEnabled(False)
        self.chk_up.toggled.connect(self.up_combo.setEnabled)
        r_up.addWidget(self.chk_up)
        r_up.addWidget(self.up_combo, stretch=1)
        self.viewLayout.addLayout(r_up)

        # 3. 星级
        r_star = QHBoxLayout()
        self.chk_rarity = CheckBox("修改星级", self)
        self.rarity_combo = ComboBox(self)
        for star in (5, 4, 3):
            self.rarity_combo.addItem(f"{star}★", userData=star)
        self.rarity_combo.setEnabled(False)
        self.chk_rarity.toggled.connect(self.rarity_combo.setEnabled)
        r_star.addWidget(self.chk_rarity)
        r_star.addWidget(self.rarity_combo, stretch=1)
        self.viewLayout.addLayout(r_star)

        # 4. 类型
        r_type = QHBoxLayout()
        self.chk_type = CheckBox("修改类型", self)
        self.type_combo = ComboBox(self)
        self.type_combo.addItem("旅人", userData=ItemType.TREKKER)
        self.type_combo.addItem("秘纹", userData=ItemType.DISC)
        self.type_combo.setEnabled(False)
        self.chk_type.toggled.connect(self.type_combo.setEnabled)
        r_type.addWidget(self.chk_type)
        r_type.addWidget(self.type_combo, stretch=1)
        self.viewLayout.addLayout(r_type)

        self.yesButton.setText("应用修改")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)

    def has_any_change(self) -> bool:
        return any(
            (
                self.chk_pool.isChecked(),
                self.chk_up.isChecked(),
                self.chk_rarity.isChecked(),
                self.chk_type.isChecked(),
            )
        )


class EditRecordDialog(MessageBoxBase):
    """双击单条记录编辑弹窗（支持名称图鉴自动联想、时间与全部属性修正）。"""

    def __init__(
        self,
        state: AppState,
        record: GachaRecord,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.state = state
        self.record = record
        self.title_lbl = SubtitleLabel("编辑记录", self)
        self.viewLayout.addWidget(self.title_lbl)

        self.pool_combo = ComboBox(self)
        for idx, pt in enumerate(PoolType):
            self.pool_combo.addItem(state.config.rules.pools[pt].display_name, userData=pt)
            if pt == record.pool_type:
                self.pool_combo.setCurrentIndex(idx)
        self.viewLayout.addWidget(BodyLabel("卡池", self))
        self.viewLayout.addWidget(self.pool_combo)

        self.name_edit = LineEdit(self)
        self.name_edit.setText(record.item_name)
        self.name_edit.setPlaceholderText("旅人或秘纹名称（支持输入关键字联想）")
        catalog_names = [it.name for it in state.config.items.items]
        completer = QCompleter(catalog_names, self.name_edit)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.name_edit.setCompleter(completer)
        self.viewLayout.addWidget(BodyLabel("名称", self))
        self.viewLayout.addWidget(self.name_edit)

        row = QHBoxLayout()
        self.rarity_combo = ComboBox(self)
        for idx, star in enumerate((5, 4, 3)):
            self.rarity_combo.addItem(f"{star}★", userData=star)
            if star == record.rarity:
                self.rarity_combo.setCurrentIndex(idx)
        self.type_combo = ComboBox(self)
        type_opts = (
            ("旅人", ItemType.TREKKER),
            ("秘纹", ItemType.DISC),
            ("未知", ItemType.UNKNOWN),
        )
        for idx, (label, itype) in enumerate(type_opts):
            self.type_combo.addItem(label, userData=itype)
            if itype == record.item_type:
                self.type_combo.setCurrentIndex(idx)
        self.up_combo = ComboBox(self)
        self.up_combo.addItem("默认 (-)", userData=None)
        self.up_combo.addItem("UP", userData=True)
        self.up_combo.addItem("歪", userData=False)
        if record.is_rate_up is True:
            self.up_combo.setCurrentIndex(1)
        elif record.is_rate_up is False:
            self.up_combo.setCurrentIndex(2)
        else:
            self.up_combo.setCurrentIndex(0)

        row.addWidget(self.rarity_combo)
        row.addWidget(self.type_combo)
        row.addWidget(self.up_combo)
        self.viewLayout.addLayout(row)

        self.time_edit = LineEdit(self)
        self.time_edit.setText(record.pulled_at)
        self.viewLayout.addWidget(BodyLabel("时间（YYYY-MM-DD HH:MM:SS）", self))
        self.viewLayout.addWidget(self.time_edit)

        self.yesButton.setText("保存修改")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)


@dataclass(frozen=True)
class _UndoSnapshot:
    """历史记录一步撤销快照（支持撤销删除或撤销修改）。"""

    kind: str  # "delete" | "update"
    description: str
    records: tuple[GachaRecord, ...]


class HistoryInterface(QWidget):
    """抽卡历史检索与校对页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._scale = 1.0
        self._displayed: list[GachaRecord] = []
        self._undo_stack: list[_UndoSnapshot] = []
        self._last_account_id: int | None = None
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
        fc_layout = QVBoxLayout(filter_card)
        fc_layout.setContentsMargins(14, 10, 14, 10)
        fc_layout.setSpacing(8)

        f_row = QHBoxLayout()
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

        self.source_filter = ComboBox(filter_card)
        self.source_filter.addItem("全部来源", userData=None)
        self.source_filter.addItem("画面识别", userData=RecordSource.OCR)
        self.source_filter.addItem("档案导入", userData=RecordSource.IMPORT)
        self.source_filter.addItem("手工补录", userData=RecordSource.MANUAL)
        self.source_filter.currentIndexChanged.connect(self._on_filter_changed)
        f_row.addWidget(self.source_filter)

        self.unknown_only_chk = CheckBox("仅未收录", filter_card)
        self.unknown_only_chk.setToolTip(
            "仅显示名称未匹配到图鉴词典的记录，便于快速定位并双击修正 OCR 错字"
        )
        self.unknown_only_chk.toggled.connect(lambda _c: self._on_filter_changed())
        f_row.addWidget(self.unknown_only_chk)

        self.search_edit = SearchLineEdit(filter_card)
        self.search_edit.setPlaceholderText("搜索名称…（双击任意行可编辑）")
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        f_row.addWidget(self.search_edit, stretch=1)
        fc_layout.addLayout(f_row)

        # 多选与批量处理操作栏
        b_row = QHBoxLayout()
        b_row.setSpacing(8)

        self.select_all_btn = PushButton("全选本页", filter_card)
        self.select_all_btn.clicked.connect(self._on_select_all_page)
        b_row.addWidget(self.select_all_btn)

        self.invert_select_btn = PushButton("反选", filter_card)
        self.invert_select_btn.clicked.connect(self._on_invert_selection)
        b_row.addWidget(self.invert_select_btn)

        self.clear_select_btn = PushButton("取消勾选", filter_card)
        self.clear_select_btn.setEnabled(False)
        self.clear_select_btn.clicked.connect(self._on_clear_selection)
        b_row.addWidget(self.clear_select_btn)

        self.selected_lbl = CaptionLabel("可勾选左侧复选框或 Ctrl/Shift 多选", filter_card)
        b_row.addWidget(self.selected_lbl)
        b_row.addStretch(1)

        self.batch_edit_btn = PushButton(FluentIcon.EDIT, "批量修改", filter_card)
        self.batch_edit_btn.clicked.connect(self._on_batch_edit_selected)
        b_row.addWidget(self.batch_edit_btn)

        self.toggle_up_btn = PushButton(FluentIcon.TAG, "切换 UP", filter_card)
        self.toggle_up_btn.clicked.connect(self._on_toggle_selected_rate_up)
        b_row.addWidget(self.toggle_up_btn)

        self.delete_btn = PushButton(FluentIcon.DELETE, "删除", filter_card)
        self.delete_btn.clicked.connect(self._on_delete_selected)
        b_row.addWidget(self.delete_btn)

        self.undo_btn = PushButton(FluentIcon.RETURN, "撤销", filter_card)
        self.undo_btn.setEnabled(False)
        self.undo_btn.setToolTip("暂无可撤销操作")
        self.undo_btn.clicked.connect(self._on_undo_last_action)
        b_row.addWidget(self.undo_btn)
        fc_layout.addLayout(b_row)
        root.addWidget(filter_card)

        self.table = TableWidget(self)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["选择", "时间", "卡池", "名称", "类型", "星级", "UP", "来源"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setIconSize(QSize(26, 26))
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 48)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for col in (4, 5, 6, 7):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.itemSelectionChanged.connect(self._update_selection_state)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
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

    def apply_scale(self, ratio: float) -> None:
        if abs(self._scale - ratio) < 0.005:
            return
        self._scale = ratio
        icon_px = max(18, round(26 * ratio))
        self.table.setIconSize(QSize(icon_px, icon_px))
        self.table.setColumnWidth(0, max(38, round(48 * ratio)))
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
        cur_acc_id = self.state.current_account.id
        if self._last_account_id is not None and self._last_account_id != cur_acc_id:
            self._undo_stack.clear()
            self._sync_undo_button()
        self._last_account_id = cur_acc_id

        pool_val = self.pool_filter.currentData()
        rarity_val = self.rarity_filter.currentData()
        source_val = self.source_filter.currentData()
        unknown_only = self.unknown_only_chk.isChecked()
        keyword = self.search_edit.text().strip() or None

        base_filter = RecordFilter(
            account_id=self.state.current_account.id,
            pool_type=pool_val if isinstance(pool_val, PoolType) else None,
            rarity=rarity_val if isinstance(rarity_val, int) else None,
            source=source_val if isinstance(source_val, RecordSource) else None,
            keyword=keyword,
        )
        if unknown_only:
            all_matched = [
                r
                for r in self.state.db.list_records(base_filter, ascending=False)
                if self.state.config.find_item(r.item_name) is None
            ]
            total = len(all_matched)
            self._total_pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
            self._current_page = max(1, min(self._current_page, self._total_pages))
            start = (self._current_page - 1) * HISTORY_PAGE_SIZE
            records = all_matched[start : start + HISTORY_PAGE_SIZE]
        else:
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

        icon_px = max(18, round(26 * self._scale))
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(records))
            for row_idx, rec in enumerate(records):
                chk_item = QTableWidgetItem("")
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                chk_item.setCheckState(Qt.CheckState.Unchecked)
                self.table.setItem(row_idx, 0, chk_item)

                pool_name = self.state.config.rules.pools[rec.pool_type].display_name
                up_text = "-" if rec.is_rate_up is None else ("UP" if rec.is_rate_up else "歪")
                is_unknown = self.state.config.find_item(rec.item_name) is None
                vals = [
                    rec.pulled_at,
                    pool_name,
                    rec.item_name,
                    ITEM_TYPE_LABELS[rec.item_type],
                    f"{rec.rarity}★",
                    up_text,
                    SOURCE_LABELS[rec.source],
                ]
                for offset, txt in enumerate(vals):
                    col_idx = offset + 1
                    item = QTableWidgetItem(txt)
                    if col_idx == 3:
                        item.setIcon(
                            get_item_avatar_icon(
                                rec.item_name,
                                size=icon_px,
                                item_type=rec.item_type,
                                rarity=rec.rarity,
                                is_rate_up=rec.is_rate_up,
                            )
                        )
                        if is_unknown:
                            item.setToolTip("词典未收录此名称，双击该行可快速修正错字")
                    if rec.rarity == 5:
                        item.setForeground(QColor("#F59E0B"))
                    elif rec.rarity == 4:
                        item.setForeground(QColor("#A78BFA"))
                    self.table.setItem(row_idx, col_idx, item)
        finally:
            self.table.blockSignals(False)
        self._update_selection_state()

    def set_row_checked(self, row_idx: int, checked: bool) -> None:
        """设置指定行的复选框勾选状态并同步批量工具栏。"""
        item = self.table.item(row_idx, 0)
        if item is not None:
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._update_selection_state()

    def _on_select_all_page(self) -> None:
        self.table.blockSignals(True)
        try:
            for row_idx in range(self.table.rowCount()):
                item = self.table.item(row_idx, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Checked)
        finally:
            self.table.blockSignals(False)
        self._update_selection_state()

    def _on_invert_selection(self) -> None:
        self.table.blockSignals(True)
        try:
            for row_idx in range(self.table.rowCount()):
                item = self.table.item(row_idx, 0)
                if item is not None:
                    next_state = (
                        Qt.CheckState.Unchecked
                        if item.checkState() == Qt.CheckState.Checked
                        else Qt.CheckState.Checked
                    )
                    item.setCheckState(next_state)
        finally:
            self.table.blockSignals(False)
        self._update_selection_state()

    def _on_clear_selection(self) -> None:
        self.table.blockSignals(True)
        try:
            for row_idx in range(self.table.rowCount()):
                item = self.table.item(row_idx, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.table.blockSignals(False)
        self.table.clearSelection()
        self._update_selection_state()

    def _checked_records(self) -> list[GachaRecord]:
        picked: list[GachaRecord] = []
        for row_idx, rec in enumerate(self._displayed):
            item = self.table.item(row_idx, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                picked.append(rec)
        return picked

    def _highlighted_records(self) -> list[GachaRecord]:
        sel_model = self.table.selectionModel()
        if sel_model is not None:
            rows = sorted({idx.row() for idx in sel_model.selectedRows()})
            picked = [self._displayed[r] for r in rows if 0 <= r < len(self._displayed)]
            if picked:
                return picked
        cur = int(self.table.currentRow())
        if 0 <= cur < len(self._displayed):
            return [self._displayed[cur]]
        return []

    def _target_records(self) -> list[GachaRecord]:
        """优先返回已勾选记录；未勾选时回退为当前高亮选中的单/多行记录。"""
        checked = self._checked_records()
        return checked if checked else self._highlighted_records()

    def _selected_record(self) -> GachaRecord | None:
        targets = self._target_records()
        return targets[0] if targets else None

    def _update_selection_state(self) -> None:
        checked_n = len(self._checked_records())
        targets_n = len(self._target_records())
        has_rows = len(self._displayed) > 0
        self.select_all_btn.setEnabled(has_rows)
        self.invert_select_btn.setEnabled(has_rows)
        self.clear_select_btn.setEnabled(checked_n > 0)

        if checked_n > 0:
            self.selected_lbl.setText(f"已勾选 {checked_n} 条")
        elif targets_n > 1:
            self.selected_lbl.setText(f"已选中 {targets_n} 条")
        elif targets_n == 1:
            self.selected_lbl.setText("已选中 1 条")
        else:
            self.selected_lbl.setText("可勾选左侧复选框或 Ctrl/Shift 多选")

        suffix = f" ({targets_n})" if targets_n > 1 else ""
        self.batch_edit_btn.setText(f"批量修改{suffix}")
        self.toggle_up_btn.setText(f"切换 UP{suffix}")
        self.delete_btn.setText(f"删除{suffix}")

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

    def _push_undo(self, kind: str, description: str, records: list[GachaRecord]) -> None:
        if not records:
            return
        self._undo_stack.append(
            _UndoSnapshot(kind=kind, description=description, records=tuple(records))
        )
        if len(self._undo_stack) > 10:
            self._undo_stack.pop(0)
        self._sync_undo_button()

    def _sync_undo_button(self) -> None:
        if self._undo_stack:
            top = self._undo_stack[-1]
            self.undo_btn.setEnabled(True)
            self.undo_btn.setToolTip(f"撤销：{top.description}")
        else:
            self.undo_btn.setEnabled(False)
            self.undo_btn.setToolTip("暂无可撤销操作")

    def _on_undo_last_action(self) -> None:
        if not self._undo_stack:
            return
        snap = self._undo_stack.pop()
        self._sync_undo_button()
        try:
            if snap.kind == "delete":
                restored = self.state.db.restore_deleted_records(snap.records)
            else:
                restored = self.state.db.restore_updated_records(snap.records)
            self.state.refresh_data()
            InfoBar.success(
                title="已撤销上次操作",
                content=html_escape(f"{snap.description}（还原 {restored} 条）"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2800,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="撤销失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_cell_double_clicked(self, row: int, col: int) -> None:
        if col == 0 or not (0 <= row < len(self._displayed)):
            return
        rec = self._displayed[row]
        dlg = EditRecordDialog(self.state, rec, self.window())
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

            up_raw = dlg.up_combo.currentData()
            new_up: bool | None = up_raw if isinstance(up_raw, bool) else None
            if not self._rate_up_allowed(pool_type, rarity):
                new_up = None

            banner = self.state.config.match_banner(pool_type, pulled_at, item_name=item_name)
            banner_id = banner.banner_id if banner is not None else None

            self.state.db.update_record(
                rec.id,
                item_name=item_name,
                item_type=item_type,
                rarity=rarity,
                is_rate_up=new_up,
                update_is_rate_up=True,
                banner_id=banner_id,
                update_banner_id=True,
                pool_type=pool_type,
                pulled_at=pulled_at,
            )
            self._push_undo("update", f"编辑「{rec.item_name}」", [rec])
            self.state.refresh_data()
            InfoBar.success(
                title="记录已更新",
                content=html_escape(f"{rarity}★ {item_name}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2400,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="编辑失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _rate_up_allowed(self, pool_type: PoolType, rarity: int) -> bool:
        pool_rule = self.state.config.rules.pools[pool_type]
        return pool_rule.rate_up_share_5star is not None and rarity >= 4

    def _resolve_banner_id_for_batch(
        self, rec: GachaRecord, new_pool: PoolType, _new_rarity: int
    ) -> str | None:
        banner = self.state.config.match_banner(new_pool, rec.pulled_at, item_name=rec.item_name)
        return banner.banner_id if banner is not None else None

    def _on_batch_edit_selected(self) -> None:
        targets = self._target_records()
        if not targets:
            InfoBar.warning(
                title="请先勾选或选中记录",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
            return

        dlg = BatchEditDialog(self.state, len(targets), self.window())
        if not dlg.exec():
            return
        if not dlg.has_any_change():
            InfoBar.warning(
                title="未勾选任何修改项",
                content="请至少勾选一个要修改的字段",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2400,
                parent=self.window(),
            )
            return

        pool_val = dlg.pool_combo.currentData() if dlg.chk_pool.isChecked() else None
        new_pool = pool_val if isinstance(pool_val, PoolType) else None
        type_val = dlg.type_combo.currentData() if dlg.chk_type.isChecked() else None
        new_type = type_val if isinstance(type_val, ItemType) else None
        new_rarity = int(dlg.rarity_combo.currentData()) if dlg.chk_rarity.isChecked() else None
        update_up = dlg.chk_up.isChecked()
        up_raw = dlg.up_combo.currentData() if update_up else None
        new_up: bool | None = up_raw if isinstance(up_raw, bool) else None

        try:
            updated, skipped = self.state.db.batch_update_records(
                [r.id for r in targets],
                pool_type=new_pool,
                item_type=new_type,
                rarity=new_rarity,
                is_rate_up=new_up,
                update_is_rate_up=update_up,
                banner_id_resolver=self._resolve_banner_id_for_batch,
                rate_up_guard=self._rate_up_allowed,
            )
            if updated > 0:
                self._push_undo("update", f"批量修改 {updated} 条记录", targets)
                self.state.refresh_data()
                detail = f"已更新 {updated} 条" + (
                    f"（跳过 {skipped} 条不适用或指纹冲突记录）" if skipped > 0 else ""
                )
                InfoBar.success(
                    title="批量修改完成",
                    content=detail,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=3000,
                    parent=self.window(),
                )
            else:
                InfoBar.warning(
                    title="未修改任何记录",
                    content="所选记录均不满足条件或存在重复记录冲突",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=3000,
                    parent=self.window(),
                )
        except Exception as exc:
            InfoBar.error(
                title="批量修改失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_toggle_selected_rate_up(self) -> None:
        targets = self._target_records()
        if not targets:
            InfoBar.warning(
                title="请先选择记录",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
            return

        try:
            updated, skipped = self.state.db.batch_update_records(
                [r.id for r in targets],
                toggle_is_rate_up=True,
                rate_up_guard=self._rate_up_allowed,
            )
            if updated == 0:
                InfoBar.warning(
                    title="无法切换 UP",
                    content="仅限定池 4★/5★ 支持",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=2500,
                    parent=self.window(),
                )
                return
            self._push_undo("update", f"切换 UP（{updated} 条）", targets)
            self.state.refresh_data()
            if len(targets) == 1:
                rec = targets[0]
                next_state = rec.is_rate_up is not True
                detail = f"{rec.item_name} → {'UP' if next_state else '歪'}"
            else:
                detail = f"已切换 {updated} 条" + (
                    f"（跳过 {skipped} 条非限定池/3★）" if skipped > 0 else ""
                )
            InfoBar.success(
                title="已更新 UP 状态",
                content=html_escape(detail),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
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
        targets = self._target_records()
        if not targets:
            InfoBar.warning(
                title="请先选择记录",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
            return

        if len(targets) == 1:
            rec = targets[0]
            prompt = html_escape(f"删除 {rec.pulled_at} 的 {rec.rarity}★「{rec.item_name}」？")
            title = "删除记录"
        else:
            preview = "、".join(f"{r.rarity}★{r.item_name}" for r in targets[:3])
            more = (
                f" 等共 {len(targets)} 条记录"
                if len(targets) > 3
                else f"（共 {len(targets)} 条）"
            )
            prompt = html_escape(f"确认批量删除 {preview}{more}？此操作不可撤销。")
            title = f"批量删除（{len(targets)} 条）"

        confirm = MessageBox(title, prompt, self.window())
        if confirm.exec():
            deleted = self.state.db.delete_records([r.id for r in targets])
            if deleted > 0:
                self._push_undo("delete", f"删除 {deleted} 条记录", targets)
            self.state.refresh_data()
            InfoBar.success(
                title="已删除",
                content=f"共移除 {deleted} 条记录",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
