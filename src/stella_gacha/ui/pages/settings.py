"""规则与系统设置页面：多账号管理、主题、SQLite 备份及 rules/api_profile 编辑器。"""

from __future__ import annotations

import json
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
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from stella_gacha import __version__
from stella_gacha.config_loader import deep_merge_dict
from stella_gacha.models.schema import PoolType, Region
from stella_gacha.ui.state import AppState


class SettingsInterface(ScrollArea):
    """账号管理、主题外观、规则定制与接口配置页。"""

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
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(18)

        root.addWidget(TitleLabel("规则与系统设置", container))

        # 1. 多账号管理卡片
        acct_card = CardWidget(container)
        al = QVBoxLayout(acct_card)
        al.setContentsMargins(22, 18, 22, 18)
        al.setSpacing(12)
        al.addWidget(SubtitleLabel("多账号与区服管理", acct_card))

        add_row = QHBoxLayout()
        self.new_uid_edit = LineEdit(acct_card)
        self.new_uid_edit.setPlaceholderText("输入新账号 UID")
        self.new_nick_edit = LineEdit(acct_card)
        self.new_nick_edit.setPlaceholderText("输入昵称（如：星塔大号）")
        self.new_region_combo = ComboBox(acct_card)
        self.new_region_combo.addItem("国服 (cn)", userData=Region.CN)
        self.new_region_combo.addItem("国际服 (global)", userData=Region.GLOBAL)
        self.new_region_combo.addItem("日服 (jp)", userData=Region.JP)
        add_acct_btn = PrimaryPushButton(FluentIcon.ADD, "新增账号", acct_card)
        add_acct_btn.clicked.connect(self._on_create_account)
        add_row.addWidget(self.new_uid_edit, stretch=1)
        add_row.addWidget(self.new_nick_edit, stretch=1)
        add_row.addWidget(self.new_region_combo)
        add_row.addWidget(add_acct_btn)
        al.addLayout(add_row)

        cur_row = QHBoxLayout()
        self.cur_acct_lbl = BodyLabel("", acct_card)
        self.cur_acct_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.rename_edit = LineEdit(acct_card)
        self.rename_edit.setPlaceholderText("修改当前账号昵称")
        rename_btn = PushButton("重命名", acct_card)
        rename_btn.clicked.connect(self._on_rename_account)
        del_acct_btn = PushButton(FluentIcon.DELETE, "删除当前账号", acct_card)
        del_acct_btn.clicked.connect(self._on_delete_account)
        cur_row.addWidget(self.cur_acct_lbl)
        cur_row.addStretch(1)
        cur_row.addWidget(self.rename_edit)
        cur_row.addWidget(rename_btn)
        cur_row.addWidget(del_acct_btn)
        al.addLayout(cur_row)
        root.addWidget(acct_card)

        # 2. 外观主题与数据备份卡片
        ui_card = CardWidget(container)
        ul = QHBoxLayout(ui_card)
        ul.setContentsMargins(22, 16, 22, 16)
        ul.setSpacing(14)
        ul.addWidget(SubtitleLabel("外观主题与本地数据", ui_card))
        ul.addStretch(1)

        ul.addWidget(BodyLabel("界面主题：", ui_card))
        self.theme_combo = ComboBox(ui_card)
        self.theme_combo.addItem("深色模式", userData="dark")
        self.theme_combo.addItem("浅色模式", userData="light")
        self.theme_combo.addItem("跟随系统", userData="auto")
        mode = self.state.get_theme_mode()
        self.theme_combo.setCurrentIndex({"dark": 0, "light": 1, "auto": 2}.get(mode, 0))
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        ul.addWidget(self.theme_combo)

        ul.addWidget(BodyLabel("页面切换动画：", ui_card))
        self.page_ani_switch = SwitchButton(ui_card)
        self.page_ani_switch.setChecked(self.state.get_page_animation_enabled())
        self.page_ani_switch.checkedChanged.connect(self.state.set_page_animation_enabled)
        ul.addWidget(self.page_ani_switch)

        backup_btn = PushButton(FluentIcon.SAVE, "备份 SQLite 数据库", ui_card)
        backup_btn.clicked.connect(self._on_backup_db)
        ul.addWidget(backup_btn)

        open_data_btn = PushButton(FluentIcon.FOLDER, "打开数据目录", ui_card)
        open_data_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.state.paths.data_dir)))
        )
        ul.addWidget(open_data_btn)
        root.addWidget(ui_card)

        # 3. 卡池规则参数编辑（configs/rules.json）
        rules_card = CardWidget(container)
        rl = QVBoxLayout(rules_card)
        rl.setContentsMargins(22, 18, 22, 18)
        rl.setSpacing(12)

        r_head = QHBoxLayout()
        r_head.addWidget(SubtitleLabel("卡池概率与双轨保底规则（configs/rules.json）", rules_card))
        r_head.addStretch(1)
        reset_rules_btn = PushButton("恢复公测默认", rules_card)
        reset_rules_btn.clicked.connect(self._on_reset_rules)
        save_rules_btn = PrimaryPushButton(FluentIcon.SAVE, "保存规则覆盖", rules_card)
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

        grid.addWidget(BodyLabel("单抽青辉石消耗", rules_card), 0, 0)
        grid.addWidget(self.spin_per_pull, 0, 1)
        grid.addWidget(BodyLabel("五星基础概率", rules_card), 0, 2)
        grid.addWidget(self.spin_5_rate, 0, 3)
        grid.addWidget(BodyLabel("四星基础概率", rules_card), 0, 4)
        grid.addWidget(self.spin_4_rate, 0, 5)

        grid.addWidget(BodyLabel("旅人限时硬保底", rules_card), 1, 0)
        grid.addWidget(self.spin_trekker_pity, 1, 1)
        grid.addWidget(BodyLabel("旅人单池直领井", rules_card), 1, 2)
        grid.addWidget(self.spin_trekker_spark, 1, 3)
        grid.addWidget(BodyLabel("秘纹限时硬保底", rules_card), 1, 4)
        grid.addWidget(self.spin_disc_pity, 1, 5)
        rl.addLayout(grid)
        root.addWidget(rules_card)

        # 4. 缓存与 HTTP 接口配置编辑器（configs/api_profile.json）
        api_card = CardWidget(container)
        apl = QVBoxLayout(api_card)
        apl.setContentsMargins(22, 18, 22, 18)
        apl.setSpacing(10)

        a_head = QHBoxLayout()
        a_head.addWidget(
            SubtitleLabel("缓存与 HTTP 接口适配配置（configs/api_profile.json）", api_card)
        )
        a_head.addStretch(1)
        reset_api_btn = PushButton("恢复默认模板", api_card)
        reset_api_btn.clicked.connect(self._on_reset_api_profile)
        save_api_btn = PrimaryPushButton(FluentIcon.SAVE, "校验并保存 JSON", api_card)
        save_api_btn.clicked.connect(self._on_save_api_profile)
        a_head.addWidget(reset_api_btn)
        a_head.addWidget(save_api_btn)
        apl.addLayout(a_head)

        apl.addWidget(
            CaptionLabel(
                "提示：实机抓包确认目标区服接口后，可直接在此微调缓存 glob、URL 正则、"
                "分页参数与 JSON 字段映射，无需修改代码。",
                api_card,
            )
        )
        self.api_json_edit = PlainTextEdit(api_card)
        self.api_json_edit.setMinimumHeight(210)
        apl.addWidget(self.api_json_edit)
        root.addWidget(api_card)

        # 5. 关于与免责声明
        about_card = CardWidget(container)
        abl = QVBoxLayout(about_card)
        abl.setContentsMargins(22, 16, 22, 16)
        abl.setSpacing(6)
        abl.addWidget(
            SubtitleLabel(
                f"关于 StellaSora Gacha Analyzer v{__version__}（MIT 开源项目）",
                about_card,
            )
        )
        disclaimer = CaptionLabel(
            "安全与隐私提示：本工具以明文 SQLite 存储本地抽卡记录（不含任何密码或授权 Token），"
            "仅允许 HTTPS 且命中官方域名白名单的请求，绝不向第三方服务器上传数据。"
            "备份的 .db/.json/.csv 文件及未开启「隐藏 UID」的战报图片包含账号 UID 与昵称，"
            "请妥善保管并注意公开分享隐私。"
            "本项目与《星塔旅人》官方及悠星网络（Yostar）无任何隶属关系。",
            about_card,
        )
        disclaimer.setWordWrap(True)
        abl.addWidget(disclaimer)
        root.addWidget(about_card)
        root.addStretch(1)

        self._syncing_theme = False
        self.state.accounts_changed.connect(self._refresh_account_info)
        self.state.data_changed.connect(self._refresh_account_info)
        self.state.config_changed.connect(self._load_config_fields)
        self.state.theme_changed.connect(self._sync_theme_combo)
        self.state.page_animation_changed.connect(self._sync_page_ani_switch)
        self._refresh_account_info()
        self._load_config_fields()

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

    def _refresh_account_info(self) -> None:
        acc = self.state.current_account
        self.cur_acct_lbl.setText(f"当前账号：{acc.nickname}（UID {acc.uid} · {acc.region.value}）")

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

        api_dict = self.state.config.api_profile.model_dump(mode="json")
        self.api_json_edit.setPlainText(json.dumps(api_dict, ensure_ascii=False, indent=2))

    def _on_create_account(self) -> None:
        uid = self.new_uid_edit.text().strip()
        nick = self.new_nick_edit.text().strip() or f"旅人 {uid[-4:]}"
        region = self.new_region_combo.currentData()
        assert isinstance(region, Region)
        if not uid:
            InfoBar.warning(
                title="UID 不能为空",
                content="请输入有效的玩家 UID 标识。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
            return
        try:
            self.state.create_account(uid=uid, nickname=nick, region=region)
            self.new_uid_edit.clear()
            self.new_nick_edit.clear()
            InfoBar.success(
                title="账号已创建并切换",
                content=html_escape(f"已新建账号 {nick}（UID {uid}）"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="创建账号失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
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
                title="昵称已更新",
                content=html_escape(f"当前账号已更名为「{new_nick}」"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="重命名失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self.window(),
            )

    def _on_delete_account(self) -> None:
        acc = self.state.current_account
        confirm = MessageBox(
            "确认删除账号",
            html_escape(
                f"删除账号「{acc.nickname}（UID {acc.uid}）」将同时级联清空"
                "其名下全部本地抽卡记录与快照，确定继续吗？"
            ),
            self.window(),
        )
        if confirm.exec():
            self.state.delete_account(acc.id)
            InfoBar.success(
                title="账号已删除",
                content="已自动切换至可用账号。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )

    def _on_theme_changed(self, _index: int) -> None:
        if self._syncing_theme:
            return
        mode = self.theme_combo.currentData()
        if isinstance(mode, str):
            self.state.set_theme_mode(mode)

    def _on_backup_db(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_dest = self.state.paths.exports_dir / f"stella_gacha_backup_{stamp}.db"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "备份本地 SQLite 数据库", str(default_dest), "SQLite 数据库 (*.db)"
        )
        if not out_path:
            return
        try:
            saved = self.state.db.backup_to(out_path)
            InfoBar.success(
                title="数据库备份成功",
                content=html_escape(f"已安全备份至：{saved.name}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="数据库备份失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )

    def _on_save_rules(self) -> None:
        p5 = round(self.spin_5_rate.value() / 100.0, 6)
        p4 = round(self.spin_4_rate.value() / 100.0, 6)
        p3 = round(1.0 - p5 - p4, 6)
        if p3 < 0.0:
            InfoBar.error(
                title="概率之和超过 100%",
                content="请确保五星与四星概率之和不超过 100%。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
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
                title="规则已保存并生效",
                content="已重新计算全卡池保底与欧非评估分位数。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="规则校验失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )

    def _on_reset_rules(self) -> None:
        self.state.config_loader.reset_override("rules")
        self.state.reload_config()
        InfoBar.success(
            title="已恢复公测默认规则",
            content="5★ 2.0% · 旅人 160 共享保底 + 120 井 · 秘纹 120 保底。",
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
            parent=self.window(),
        )

    def _on_save_api_profile(self) -> None:
        try:
            parsed = json.loads(self.api_json_edit.toPlainText())
            if not isinstance(parsed, dict):
                raise ValueError("JSON 根节点必须是对象")
            self.state.config_loader.save_override("api_profile", parsed)
            self.state.reload_config()
            InfoBar.success(
                title="接口配置已保存",
                content="configs/api_profile.json 覆盖配置校验通过并立即生效。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            InfoBar.error(
                title="接口配置校验失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
                parent=self.window(),
            )

    def _on_reset_api_profile(self) -> None:
        self.state.config_loader.reset_override("api_profile")
        self.state.reload_config()
        InfoBar.success(
            title="已恢复默认接口模板",
            content="configs/api_profile.json 已重置为默认值。",
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3000,
            parent=self.window(),
        )
