"""桌面端全局响应式状态中枢：统一管理配置、SQLite 连接、当前账号与统计/欧非缓存。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from stella_gacha.analytics.item_icons import get_default_item_icon_registry
from stella_gacha.analytics.luck_engine import LuckEngine, LuckReport
from stella_gacha.analytics.stats import AccountStats, StatsEngine
from stella_gacha.collectors.base import CollectedPayload, SyncPersistResult
from stella_gacha.collectors.dedup import persist_collected_payload
from stella_gacha.collectors.file_io import import_ssgf_json
from stella_gacha.config_loader import ConfigBundle, ConfigLoader
from stella_gacha.models.database import Database
from stella_gacha.models.schema import (
    Account,
    AccountCreate,
    GachaRecord,
    LuckSnapshot,
    LuckSnapshotCreate,
    RecordFilter,
    Region,
)
from stella_gacha.paths import AppPaths, get_app_paths
from stella_gacha.ui.scaling import DEFAULT_UI_SCALE, clamp_ui_scale
from stella_gacha.ui.widgets.item_avatar import clear_qt_avatar_cache


class AppState(QObject):
    """单一可信数据源（Single Source of Truth），通过 Qt 信号驱动全部 6 大页面实时刷新。"""

    accounts_changed = Signal()
    data_changed = Signal()
    config_changed = Signal()
    theme_changed = Signal(str)
    hide_uid_changed = Signal(bool)
    page_animation_changed = Signal(bool)
    ui_scale_changed = Signal(float)
    navigate_requested = Signal(str)

    def __init__(
        self,
        *,
        paths: AppPaths | None = None,
        simulations: int = 50_000,
    ) -> None:
        super().__init__()
        self.paths = paths or get_app_paths()
        self.paths.ensure_user_dirs()
        self.config_loader = ConfigLoader(self.paths)
        self.config: ConfigBundle = self.config_loader.load()
        get_default_item_icon_registry(config=self.config, paths=self.paths, force_refresh=True)
        clear_qt_avatar_cache()
        self.db = Database(self.paths.db_path)
        self.simulations = simulations

        self._current_account_id: int | None = None
        self._cached_records: list[GachaRecord] = []
        self._cached_stats: AccountStats | None = None
        self._cached_report: LuckReport | None = None

        self._bootstrap_account()
        self._recompute_cache()

    def close(self) -> None:
        self.db.close()

    def _bootstrap_account(self) -> None:
        accounts = self.db.list_accounts()
        saved_id = self.db.get_setting("current_account_id")
        if isinstance(saved_id, int) and any(a.id == saved_id for a in accounts):
            self._current_account_id = saved_id
            return
        if accounts:
            self._current_account_id = accounts[0].id
        else:
            default_acc = self.db.create_account(
                AccountCreate(uid="default", nickname="默认旅人账号", region=Region.CN)
            )
            self._current_account_id = default_acc.id
        self.db.set_setting("current_account_id", self._current_account_id)

    @property
    def current_account(self) -> Account:
        if self._current_account_id is not None:
            acc = self.db.get_account(self._current_account_id)
            if acc is not None:
                return acc
        self._bootstrap_account()
        assert self._current_account_id is not None
        acc = self.db.get_account(self._current_account_id)
        assert acc is not None
        return acc

    def list_accounts(self) -> list[Account]:
        return self.db.list_accounts()

    def switch_account(self, account_id: int) -> None:
        if self._current_account_id == account_id:
            return
        if self.db.get_account(account_id) is None:
            return
        self._current_account_id = account_id
        self.db.set_setting("current_account_id", account_id)
        self._recompute_cache()
        self.data_changed.emit()

    def create_account(self, uid: str, nickname: str, region: Region) -> Account:
        acc = self.db.create_account(AccountCreate(uid=uid, nickname=nickname, region=region))
        self._current_account_id = acc.id
        self.db.set_setting("current_account_id", acc.id)
        self._recompute_cache()
        self.accounts_changed.emit()
        self.data_changed.emit()
        return acc

    def rename_current_account(self, nickname: str, region: Region | None = None) -> Account:
        updated = self.db.update_account(
            self.current_account.id,
            nickname=nickname,
            region=region,
        )
        assert updated is not None
        self.accounts_changed.emit()
        self.data_changed.emit()
        return updated

    def delete_account(self, account_id: int) -> bool:
        deleted = self.db.delete_account(account_id)
        if not deleted:
            return False
        self._bootstrap_account()
        self._recompute_cache()
        self.accounts_changed.emit()
        self.data_changed.emit()
        return True

    def _recompute_cache(self) -> None:
        acc_id = self.current_account.id
        self._cached_records = self.db.list_records(RecordFilter(account_id=acc_id))
        stats_engine = StatsEngine(self.config)
        self._cached_stats = stats_engine.analyze_account(self._cached_records)
        luck_engine = LuckEngine(self.config, simulations=self.simulations)
        self._cached_report = luck_engine.evaluate(
            self._cached_records,
            precomputed_stats=self._cached_stats,
        )

    def refresh_data(self, *, record_snapshot: bool = False) -> None:
        """重新查询本地库并刷新统计/欧非评估缓存，通知全部页面重绘。"""
        self._recompute_cache()
        if (
            record_snapshot
            and self._cached_report is not None
            and self._cached_report.total_pulls > 0
        ):
            latest = self.db.get_latest_luck_snapshot(self.current_account.id)
            if latest is None or latest.total_pulls != self._cached_report.total_pulls:
                rep = self._cached_report
                self.db.save_luck_snapshot(
                    LuckSnapshotCreate(
                        account_id=self.current_account.id,
                        total_pulls=rep.total_pulls,
                        composite_score=rep.composite_score,
                        grade=rep.grade,
                        title=rep.title,
                        snapshot_data=rep.dimensions.model_dump(),
                    )
                )
        self.data_changed.emit()

    @property
    def current_records(self) -> list[GachaRecord]:
        return self._cached_records

    @property
    def current_stats(self) -> AccountStats:
        assert self._cached_stats is not None
        return self._cached_stats

    @property
    def current_report(self) -> LuckReport:
        assert self._cached_report is not None
        return self._cached_report

    def list_snapshots(self) -> list[LuckSnapshot]:
        return self.db.list_luck_snapshots(self.current_account.id)

    def persist_payload(
        self,
        payload: CollectedPayload,
        *,
        use_current_account: bool = False,
    ) -> SyncPersistResult:
        """持久化采集/导入载荷，必要时自动切换账号并写入欧非快照。"""
        target = self.current_account if use_current_account else None
        result = persist_collected_payload(
            db=self.db,
            config=self.config,
            payload=payload,
            target_account=target,
        )
        switched = result.account.id != self._current_account_id
        self._current_account_id = result.account.id
        self.db.set_setting("current_account_id", result.account.id)
        self.refresh_data(record_snapshot=result.inserted > 0)
        if switched:
            self.accounts_changed.emit()
        return result

    def import_sample_data(self) -> SyncPersistResult:
        """一键导入内置示例 SSGF 档案以便首次启动即可体验完整图表与战报。"""
        sample_path = self.paths.assets_dir / "sample_gacha_ssgf.json"
        payload = import_ssgf_json(sample_path)
        return self.persist_payload(payload, use_current_account=False)

    def restore_database(self, backup_path: str) -> str | None:
        """从本地备份恢复 SQLite 数据库，自动保存恢复前安全副本并刷新全界面状态。"""
        safety = self.db.restore_from(backup_path, safety_backup_dir=self.paths.exports_dir)
        self._current_account_id = None
        self._bootstrap_account()
        self._recompute_cache()
        self.accounts_changed.emit()
        self.data_changed.emit()
        return safety.name if safety is not None else None

    def reload_config(self) -> None:
        self.config = self.config_loader.load()
        get_default_item_icon_registry(config=self.config, paths=self.paths, force_refresh=True)
        clear_qt_avatar_cache()
        self._recompute_cache()
        self.config_changed.emit()
        self.data_changed.emit()

    def get_theme_mode(self) -> str:
        val = self.db.get_setting("theme_mode", "dark")
        return str(val) if val in ("dark", "light", "auto") else "dark"

    def set_theme_mode(self, mode: str) -> None:
        if mode not in ("dark", "light", "auto"):
            return
        self.db.set_setting("theme_mode", mode)
        # 先切换全局 Fluent 主题再发射信号，确保图表重绘读取到最新的 isDarkTheme()
        from qfluentwidgets import Theme, setTheme

        theme_map = {"dark": Theme.DARK, "light": Theme.LIGHT, "auto": Theme.AUTO}
        setTheme(theme_map[mode])
        self.theme_changed.emit(mode)

    def get_hide_uid(self) -> bool:
        return bool(self.db.get_setting("hide_uid_in_share_card", False))

    def set_hide_uid(self, hide: bool) -> None:
        flag = bool(hide)
        if self.get_hide_uid() == flag:
            return
        self.db.set_setting("hide_uid_in_share_card", flag)
        self.hide_uid_changed.emit(flag)

    def get_page_animation_enabled(self) -> bool:
        return bool(self.db.get_setting("page_switch_animation", True))

    def set_page_animation_enabled(self, enabled: bool) -> None:
        flag = bool(enabled)
        if self.get_page_animation_enabled() == flag:
            return
        self.db.set_setting("page_switch_animation", flag)
        self.page_animation_changed.emit(flag)

    def get_ui_scale(self) -> float:
        raw = self.db.get_setting("ui_scale", DEFAULT_UI_SCALE)
        return clamp_ui_scale(raw)

    def set_ui_scale(self, scale: float) -> float:
        clamped = clamp_ui_scale(scale)
        if abs(self.get_ui_scale() - clamped) < 0.001:
            return clamped
        self.db.set_setting("ui_scale", clamped)
        self.ui_scale_changed.emit(clamped)
        return clamped
