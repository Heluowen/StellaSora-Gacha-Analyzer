"""系统设置页面：外观与全局等比缩放、多账号管理、数据备份/导出与卡池规则配置。"""

from __future__ import annotations

from datetime import datetime
from html import escape as html_escape

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
    ToolButton,
)

from stella_gacha import __version__
from stella_gacha.analytics.item_icons import import_icon_pack_zip
from stella_gacha.collectors.file_io import export_csv, export_ssgf_json, import_ssgf_json
from stella_gacha.collectors.window_capture import relaunch_current_process
from stella_gacha.config_loader import deep_merge_dict
from stella_gacha.models.schema import PoolType, Region
from stella_gacha.paths import sanitize_filename_token
from stella_gacha.ui.scaling import (
    UI_SCALE_PRESETS,
    format_ui_scale_label,
    get_startup_ui_scale,
)
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.item_avatar import clear_qt_avatar_cache


class SettingsInterface(ScrollArea):
    """外观缩放、账号管理、本地数据与卡池规则设置页。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("settings_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)

        root.addWidget(TitleLabel("设置", container))

        # 1. 外观与全局缩放卡片
        ui_card = CardWidget(container)
        u_outer = QVBoxLayout(ui_card)
        u_outer.setContentsMargins(20, 16, 20, 16)
        u_outer.setSpacing(12)
        u_outer.addWidget(SubtitleLabel("外观与缩放", ui_card))

        row1 = QHBoxLayout()
        row1.setSpacing(12)
        row1.addWidget(BodyLabel("主题", ui_card))
        self.theme_combo = ComboBox(ui_card)
        self.theme_combo.addItem("深色", userData="dark")
        self.theme_combo.addItem("浅色", userData="light")
        self.theme_combo.addItem("跟随系统", userData="auto")
        mode = self.state.get_theme_mode()
        self.theme_combo.setCurrentIndex({"dark": 0, "light": 1, "auto": 2}.get(mode, 0))
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        row1.addWidget(self.theme_combo)

        row1.addSpacing(12)
        row1.addWidget(BodyLabel("界面缩放", ui_card))
        self.scale_down_btn = ToolButton(FluentIcon.REMOVE, ui_card)
        self.scale_down_btn.setToolTip("缩小一档")
        self.scale_down_btn.clicked.connect(lambda: self._step_ui_scale(-1))
        row1.addWidget(self.scale_down_btn)

        self.scale_combo = ComboBox(ui_card)
        for preset in UI_SCALE_PRESETS:
            self.scale_combo.addItem(format_ui_scale_label(preset), userData=preset)
        self.scale_combo.currentIndexChanged.connect(self._on_scale_changed)
        row1.addWidget(self.scale_combo)

        self.scale_up_btn = ToolButton(FluentIcon.ADD, ui_card)
        self.scale_up_btn.setToolTip("放大一档")
        self.scale_up_btn.clicked.connect(lambda: self._step_ui_scale(1))
        row1.addWidget(self.scale_up_btn)

        self.restart_scale_btn = PushButton(FluentIcon.SYNC, "重启高清生效", ui_card)
        self.restart_scale_btn.setToolTip("以原生高分屏倍率重启，让侧栏与标题栏图标同样高清缩放")
        self.restart_scale_btn.clicked.connect(self._on_restart_for_scale)
        row1.addWidget(self.restart_scale_btn)

        row1.addStretch(1)
        row1.addWidget(BodyLabel("切换动画", ui_card))
        self.page_ani_switch = SwitchButton(ui_card)
        self.page_ani_switch.setChecked(self.state.get_page_animation_enabled())
        self.page_ani_switch.checkedChanged.connect(self.state.set_page_animation_enabled)
        row1.addWidget(self.page_ani_switch)
        u_outer.addLayout(row1)
        root.addWidget(ui_card)

        # 2. 多账号管理卡片
        acct_card = CardWidget(container)
        al = QVBoxLayout(acct_card)
        al.setContentsMargins(20, 16, 20, 16)
        al.setSpacing(10)
        al.addWidget(SubtitleLabel("账号", acct_card))

        add_row = QHBoxLayout()
        add_row.setSpacing(10)
        self.new_uid_edit = LineEdit(acct_card)
        self.new_uid_edit.setPlaceholderText("UID")
        self.new_nick_edit = LineEdit(acct_card)
        self.new_nick_edit.setPlaceholderText("昵称")
        self.new_region_combo = ComboBox(acct_card)
        self.new_region_combo.addItem("国服", userData=Region.CN)
        self.new_region_combo.addItem("国际服", userData=Region.GLOBAL)
        self.new_region_combo.addItem("日服", userData=Region.JP)
        add_acct_btn = PrimaryPushButton(FluentIcon.ADD, "新增", acct_card)
        add_acct_btn.clicked.connect(self._on_create_account)
        add_row.addWidget(self.new_uid_edit, stretch=1)
        add_row.addWidget(self.new_nick_edit, stretch=1)
        add_row.addWidget(self.new_region_combo)
        add_row.addWidget(add_acct_btn)
        al.addLayout(add_row)

        cur_row = QHBoxLayout()
        cur_row.setSpacing(10)
        self.cur_acct_lbl = BodyLabel("", acct_card)
        self.cur_acct_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.rename_edit = LineEdit(acct_card)
        self.rename_edit.setPlaceholderText("新昵称")
        rename_btn = PushButton("重命名", acct_card)
        rename_btn.clicked.connect(self._on_rename_account)
        del_acct_btn = PushButton(FluentIcon.DELETE, "删除", acct_card)
        del_acct_btn.clicked.connect(self._on_delete_account)
        cur_row.addWidget(self.cur_acct_lbl)
        cur_row.addStretch(1)
        cur_row.addWidget(self.rename_edit)
        cur_row.addWidget(rename_btn)
        cur_row.addWidget(del_acct_btn)
        al.addLayout(cur_row)
        root.addWidget(acct_card)

        # 3. 本地数据导入/导出、备份恢复与角色/秘纹图标包管理卡片
        data_card = CardWidget(container)
        d_outer = QVBoxLayout(data_card)
        d_outer.setContentsMargins(20, 14, 20, 14)
        d_outer.setSpacing(10)

        dl = QHBoxLayout()
        dl.setSpacing(10)
        dl.addWidget(SubtitleLabel("数据", data_card))
        dl.addStretch(1)

        self.import_json_btn = PushButton(FluentIcon.DOWNLOAD, "导入 JSON", data_card)
        self.import_json_btn.clicked.connect(self._on_import_ssgf)
        dl.addWidget(self.import_json_btn)

        export_json_btn = PushButton(FluentIcon.SAVE, "导出 JSON", data_card)
        export_json_btn.clicked.connect(self._on_export_ssgf)
        dl.addWidget(export_json_btn)

        export_csv_btn = PushButton(FluentIcon.SHARE, "导出 CSV", data_card)
        export_csv_btn.clicked.connect(self._on_export_csv)
        dl.addWidget(export_csv_btn)

        open_data_btn = PushButton(FluentIcon.FOLDER, "数据目录", data_card)
        open_data_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.state.paths.data_dir)))
        )
        dl.addWidget(open_data_btn)
        d_outer.addLayout(dl)

        backup_row = QHBoxLayout()
        backup_row.setSpacing(10)
        backup_tip = CaptionLabel(
            "SQLite 在线热备份与安全恢复（恢复前自动保存一份防误覆盖副本至 exports 目录）",
            data_card,
        )
        backup_row.addWidget(backup_tip)
        backup_row.addStretch(1)

        backup_btn = PushButton(FluentIcon.DOCUMENT, "备份数据库", data_card)
        backup_btn.clicked.connect(self._on_backup_db)
        backup_row.addWidget(backup_btn)

        self.restore_db_btn = PushButton(FluentIcon.HISTORY, "恢复备份", data_card)
        self.restore_db_btn.clicked.connect(self._on_restore_db)
        backup_row.addWidget(self.restore_db_btn)
        d_outer.addLayout(backup_row)

        icon_row = QHBoxLayout()
        icon_row.setSpacing(10)
        icon_tip = CaptionLabel(
            "内置全量旅人与秘纹头像，可导入 .zip 图标包或放入自定义图片覆盖（纯本地生效）",
            data_card,
        )
        icon_row.addWidget(icon_tip)
        icon_row.addStretch(1)

        import_icons_btn = PushButton(FluentIcon.PHOTO, "导入图标包", data_card)
        import_icons_btn.clicked.connect(self._on_import_icon_pack)
        icon_row.addWidget(import_icons_btn)

        open_icons_btn = PushButton(FluentIcon.FOLDER, "图标目录", data_card)
        open_icons_btn.clicked.connect(self._on_open_icons_dir)
        icon_row.addWidget(open_icons_btn)
        d_outer.addLayout(icon_row)
        root.addWidget(data_card)

        # 4. 卡池规则参数编辑
        rules_card = CardWidget(container)
        rl = QVBoxLayout(rules_card)
        rl.setContentsMargins(20, 16, 20, 16)
        rl.setSpacing(10)

        r_head = QHBoxLayout()
        r_head.addWidget(SubtitleLabel("卡池规则", rules_card))
        r_head.addStretch(1)
        reset_rules_btn = PushButton("恢复默认", rules_card)
        reset_rules_btn.clicked.connect(self._on_reset_rules)
        save_rules_btn = PrimaryPushButton(FluentIcon.SAVE, "保存", rules_card)
        save_rules_btn.clicked.connect(self._on_save_rules)
        r_head.addWidget(reset_rules_btn)
        r_head.addWidget(save_rules_btn)
        rl.addLayout(r_head)

        grid = QGridLayout()
        grid.setSpacing(10)

        self.spin_per_pull = SpinBox(rules_card)
        self.spin_per_pull.setRange(1, 5000)

        self.spin_5_rate = DoubleSpinBox(rules_card)
        self.spin_5_rate.setRange(0.1, 20.0)
        self.spin_5_rate.setDecimals(2)
        self.spin_5_rate.setSingleStep(0.1)
        self.spin_5_rate.setSuffix(" %")

        self.spin_4_rate = DoubleSpinBox(rules_card)
        self.spin_4_rate.setRange(0.5, 40.0)
        self.spin_4_rate.setDecimals(2)
        self.spin_4_rate.setSingleStep(0.5)
        self.spin_4_rate.setSuffix(" %")

        self.spin_trekker_pity = SpinBox(rules_card)
        self.spin_trekker_pity.setRange(10, 500)

        self.spin_trekker_spark = SpinBox(rules_card)
        self.spin_trekker_spark.setRange(10, 500)

        self.spin_disc_pity = SpinBox(rules_card)
        self.spin_disc_pity.setRange(10, 500)

        grid.addWidget(BodyLabel("单抽消耗", rules_card), 0, 0)
        grid.addWidget(self.spin_per_pull, 0, 1)
        grid.addWidget(BodyLabel("5★ 概率", rules_card), 0, 2)
        grid.addWidget(self.spin_5_rate, 0, 3)
        grid.addWidget(BodyLabel("4★ 概率", rules_card), 0, 4)
        grid.addWidget(self.spin_4_rate, 0, 5)

        grid.addWidget(BodyLabel("旅人保底", rules_card), 1, 0)
        grid.addWidget(self.spin_trekker_pity, 1, 1)
        grid.addWidget(BodyLabel("旅人直领井", rules_card), 1, 2)
        grid.addWidget(self.spin_trekker_spark, 1, 3)
        grid.addWidget(BodyLabel("秘纹保底", rules_card), 1, 4)
        grid.addWidget(self.spin_disc_pity, 1, 5)
        rl.addLayout(grid)
        root.addWidget(rules_card)

        # 5. 极简关于栏
        about_lbl = CaptionLabel(
            f"StellaSora Gacha Analyzer v{__version__} · MIT 开源 · 本地离线，与官方无关",
            container,
        )
        about_lbl.setWordWrap(True)
        root.addWidget(about_lbl)
        root.addStretch(1)

        self._syncing_theme = False
        self._syncing_scale = False
        self.state.accounts_changed.connect(self._refresh_account_info)
        self.state.data_changed.connect(self._refresh_account_info)
        self.state.config_changed.connect(self._load_config_fields)
        self.state.theme_changed.connect(self._sync_theme_combo)
        self.state.page_animation_changed.connect(self._sync_page_ani_switch)
        self.state.ui_scale_changed.connect(self._sync_scale_controls)
        self._refresh_account_info()
        self._load_config_fields()
        self._sync_scale_controls(self.state.get_ui_scale())

    def _sync_page_ani_switch(self, enabled: bool) -> None:
        if self.page_ani_switch.isChecked() != enabled:
            self.page_ani_switch.setChecked(enabled)

    def _sync_theme_combo(self, mode: str) -> None:
        target_idx = {"dark": 0, "light": 1, "auto": 2}.get(mode, 0)
        if self.theme_combo.currentIndex() == target_idx:
            return
        self._syncing_theme = True
        try:
            self.theme_combo.setCurrentIndex(target_idx)
        finally:
            self._syncing_theme = False

    def _sync_scale_controls(self, scale: float) -> None:
        nearest_idx = min(
            range(len(UI_SCALE_PRESETS)),
            key=lambda i: abs(UI_SCALE_PRESETS[i] - scale),
        )
        self._syncing_scale = True
        try:
            if self.scale_combo.currentIndex() != nearest_idx:
                self.scale_combo.setCurrentIndex(nearest_idx)
        finally:
            self._syncing_scale = False
        self.scale_down_btn.setEnabled(nearest_idx > 0)
        self.scale_up_btn.setEnabled(nearest_idx < len(UI_SCALE_PRESETS) - 1)
        need_restart = abs(scale - get_startup_ui_scale()) >= 0.005
        self.restart_scale_btn.setVisible(need_restart)

    def _step_ui_scale(self, delta: int) -> None:
        cur_idx = self.scale_combo.currentIndex()
        next_idx = max(0, min(len(UI_SCALE_PRESETS) - 1, cur_idx + delta))
        if next_idx != cur_idx:
            self.scale_combo.setCurrentIndex(next_idx)

    def _on_scale_changed(self, _index: int) -> None:
        if self._syncing_scale:
            return
        data = self.scale_combo.currentData()
        if isinstance(data, (int, float)):
            self.state.set_ui_scale(float(data))

    def _on_restart_for_scale(self) -> None:
        if relaunch_current_process():
            top_win = self.window()
            if top_win is not None:
                top_win.close()

    def _refresh_account_info(self) -> None:
        acc = self.state.current_account
        self.cur_acct_lbl.setText(f"{acc.nickname} · UID {acc.uid} ({acc.region.value})")

    def _load_config_fields(self) -> None:
        rules = self.state.config.rules
        trekker = rules.pools[PoolType.LIMITED_TREKKER]
        disc = rules.pools[PoolType.LIMITED_DISC]

        self.spin_per_pull.setValue(rules.pull_cost.per_pull)
        self.spin_5_rate.setValue(round(trekker.rates[5] * 100.0, 2))
        self.spin_4_rate.setValue(round(trekker.rates[4] * 100.0, 2))
        self.spin_trekker_pity.setValue(trekker.hard_pity)
        self.spin_trekker_spark.setValue(trekker.spark_threshold or 120)
        self.spin_disc_pity.setValue(disc.hard_pity)

    def _on_create_account(self) -> None:
        uid = self.new_uid_edit.text().strip()
        nick = self.new_nick_edit.text().strip() or f"旅人 {uid[-4:]}"
        region = self.new_region_combo.currentData()
        assert isinstance(region, Region)
        if not uid:
            InfoBar.warning(
                title="请输入 UID",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
            return
        try:
            self.state.create_account(uid=uid, nickname=nick, region=region)
            self.new_uid_edit.clear()
            self.new_nick_edit.clear()
            InfoBar.success(
                title="已新增账号",
                content=html_escape(f"{nick} ({uid})"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="创建失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_rename_account(self) -> None:
        new_nick = self.rename_edit.text().strip()
        if not new_nick:
            return
        try:
            self.state.rename_current_account(new_nick)
            self.rename_edit.clear()
            InfoBar.success(
                title="已重命名",
                content=html_escape(new_nick),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2200,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="重命名失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )

    def _on_delete_account(self) -> None:
        acc = self.state.current_account
        confirm = MessageBox(
            "删除账号",
            html_escape(f"删除「{acc.nickname}（{acc.uid}）」及其名下全部本地记录？"),
            self.window(),
        )
        if confirm.exec():
            self.state.delete_account(acc.id)
            InfoBar.success(
                title="已删除账号",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )

    def _on_theme_changed(self, _index: int) -> None:
        if self._syncing_theme:
            return
        mode = self.theme_combo.currentData()
        if isinstance(mode, str):
            self.state.set_theme_mode(mode)

    def _on_import_ssgf(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "导入 SSGF JSON 抽卡档案",
            str(self.state.paths.exports_dir),
            "JSON 存档 (*.json)",
        )
        if not selected:
            return
        try:
            payload = import_ssgf_json(selected)
            res = self.state.persist_payload(payload, use_current_account=False)
            InfoBar.success(
                title="JSON 存档导入成功",
                content=html_escape(
                    f"账号 {res.account.nickname} · 新增 {res.inserted} 条 · "
                    f"跳过重复 {res.skipped_duplicates} 条"
                ),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="导入失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4200,
                parent=self.window(),
            )

    def _on_export_ssgf(self) -> None:
        acc = self.state.current_account
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_uid = sanitize_filename_token(acc.uid)
        default_file = self.state.paths.exports_dir / f"stella_gacha_{safe_uid}_{stamp}.json"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出 JSON", str(default_file), "JSON 文件 (*.json)"
        )
        if not out_path:
            return
        try:
            saved = export_ssgf_json(
                account=acc,
                records=self.state.current_records,
                output_path=out_path,
            )
            InfoBar.success(
                title="导出成功",
                content=html_escape(saved.name),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="导出失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_export_csv(self) -> None:
        acc = self.state.current_account
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_uid = sanitize_filename_token(acc.uid)
        default_file = self.state.paths.exports_dir / f"stella_gacha_{safe_uid}_{stamp}.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出 CSV", str(default_file), "CSV 表格 (*.csv)"
        )
        if not out_path:
            return
        try:
            saved = export_csv(
                records=self.state.current_records,
                config=self.state.config,
                output_path=out_path,
            )
            InfoBar.success(
                title="导出成功",
                content=html_escape(saved.name),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="导出失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_backup_db(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_dest = self.state.paths.exports_dir / f"stella_gacha_backup_{stamp}.db"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "备份数据库", str(default_dest), "SQLite 数据库 (*.db)"
        )
        if not out_path:
            return
        try:
            saved = self.state.db.backup_to(out_path)
            InfoBar.success(
                title="备份成功",
                content=html_escape(saved.name),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="备份失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_restore_db(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择数据库备份文件",
            str(self.state.paths.exports_dir),
            "SQLite 数据库 (*.db)",
        )
        if not selected:
            return
        confirm = MessageBox(
            "恢复数据库备份",
            "将使用所选备份覆盖当前本地抽卡数据库，并自动保留一份恢复前的安全备份。是否继续？",
            self.window(),
        )
        if not confirm.exec():
            return
        try:
            safety_name = self.state.restore_database(selected)
            tip = f"已留存安全副本 {safety_name}" if safety_name else "数据已刷新"
            InfoBar.success(
                title="数据库恢复成功",
                content=html_escape(tip),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="恢复失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )

    def _on_import_icon_pack(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "导入旅人/秘纹图标包",
            str(self.state.paths.data_dir),
            "图标压缩包 (*.zip)",
        )
        if not selected:
            return
        try:
            count = import_icon_pack_zip(selected, self.state.paths.user_icons_dir)
            clear_qt_avatar_cache()
            self.state.data_changed.emit()
            if count > 0:
                InfoBar.success(
                    title="图标包已导入",
                    content=f"已加载 {count} 张自定义头像并即时刷新",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=3200,
                    parent=self.window(),
                )
            else:
                InfoBar.warning(
                    title="未发现有效图标",
                    content="压缩包内未包含 16–1024px 的 PNG/WebP/JPG 图标文件",
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=3500,
                    parent=self.window(),
                )
        except Exception as exc:
            InfoBar.error(
                title="导入失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_open_icons_dir(self) -> None:
        icons_dir = self.state.paths.user_icons_dir
        icons_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(icons_dir)))

    def _on_save_rules(self) -> None:
        p5 = round(self.spin_5_rate.value() / 100.0, 6)
        p4 = round(self.spin_4_rate.value() / 100.0, 6)
        p3 = round(1.0 - p5 - p4, 6)
        if p3 < 0.0:
            InfoBar.error(
                title="概率之和超过 100%",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
            return

        rates = {"5": p5, "4": p4, "3": p3}
        override = {
            "pull_cost": {"per_pull": int(self.spin_per_pull.value())},
            "pools": {
                "limited_trekker": {
                    "rates": rates,
                    "hard_pity": int(self.spin_trekker_pity.value()),
                    "spark_threshold": int(self.spin_trekker_spark.value()),
                },
                "limited_disc": {
                    "rates": rates,
                    "hard_pity": int(self.spin_disc_pity.value()),
                },
                "standard_trekker": {"rates": rates},
                "standard_disc": {"rates": rates},
                "beginner": {"rates": rates},
            },
        }
        try:
            existing_override = self.state.config_loader.load_override_raw("rules")
            merged_override = deep_merge_dict(existing_override, override)
            self.state.config_loader.save_override("rules", merged_override)
            self.state.reload_config()
            InfoBar.success(
                title="规则已生效",
                content="",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="保存失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_reset_rules(self) -> None:
        self.state.config_loader.reset_override("rules")
        self.state.reload_config()
        InfoBar.success(
            title="已恢复默认规则",
            content="",
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=2500,
            parent=self.window(),
        )
