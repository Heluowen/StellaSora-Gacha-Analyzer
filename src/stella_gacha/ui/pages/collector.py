"""抽卡视觉采集页面：纯离线画面 OCR 采集（手动监听 / 自动翻页 / 单页 / 截图拖入）。"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from datetime import datetime
from html import escape as html_escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from stella_gacha.collectors.base import CollectedPayload, SyncProgress
from stella_gacha.collectors.ocr_collector import ExistingRecordBrief, mask_uid_for_log
from stella_gacha.collectors.window_capture import (
    Win32WindowController,
    is_current_process_elevated,
    relaunch_as_administrator,
)
from stella_gacha.models.schema import PoolType, RecordFilter
from stella_gacha.ui.state import AppState
from stella_gacha.ui.workers import OcrSyncWorker

SUPPORTED_SCREENSHOT_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
)


class CollectorInterface(ScrollArea):
    """纯离线视觉 OCR 抽卡采集中心。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._ocr_worker: OcrSyncWorker | None = None
        self.setObjectName("collector_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAcceptDrops(True)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(16)

        root.addWidget(TitleLabel("视觉采集", container))

        # 卡片 1：离线 OCR 采集
        ocr_card = CardWidget(container)
        o_layout = QVBoxLayout(ocr_card)
        o_layout.setContentsMargins(20, 16, 20, 16)
        o_layout.setSpacing(12)

        o_head = QHBoxLayout()
        o_head.addWidget(SubtitleLabel("画面识别", ocr_card))
        o_head.addStretch(1)
        o_head.addWidget(BodyLabel("增量早停", ocr_card))
        self.ocr_incremental_switch = SwitchButton(ocr_card)
        self.ocr_incremental_switch.setChecked(True)
        o_head.addWidget(self.ocr_incremental_switch)
        o_layout.addLayout(o_head)

        o_cfg = QHBoxLayout()
        o_cfg.setSpacing(10)
        o_cfg.addWidget(BodyLabel("卡池", ocr_card))
        self.ocr_pool_combo = ComboBox(ocr_card)
        self.ocr_pool_combo.addItem("自动识别", userData=None)
        for pt in PoolType:
            self.ocr_pool_combo.addItem(
                state.config.rules.pools[pt].display_name, userData=pt
            )
        o_cfg.addWidget(self.ocr_pool_combo)

        o_cfg.addWidget(BodyLabel("间隔", ocr_card))
        self.ocr_speed_combo = ComboBox(ocr_card)
        self.ocr_speed_combo.addItem("0.20s", userData=0.20)
        self.ocr_speed_combo.addItem("0.28s", userData=0.28)
        self.ocr_speed_combo.addItem("0.48s", userData=0.48)
        self.ocr_speed_combo.addItem("0.80s", userData=0.80)
        self.ocr_speed_combo.setCurrentIndex(1)
        o_cfg.addWidget(self.ocr_speed_combo)

        o_cfg.addWidget(BodyLabel("上限", ocr_card))
        self.ocr_max_pages_spin = SpinBox(ocr_card)
        self.ocr_max_pages_spin.setRange(1, 2000)
        self.ocr_max_pages_spin.setValue(250)
        self.ocr_max_pages_spin.setMinimumWidth(110)
        o_cfg.addWidget(self.ocr_max_pages_spin)

        self.detect_game_btn = PushButton(FluentIcon.SEARCH, "探测窗口", ocr_card)
        self.detect_game_btn.clicked.connect(self._on_detect_game_window)
        o_cfg.addWidget(self.detect_game_btn)

        self.relaunch_admin_btn = PushButton(FluentIcon.CERTIFICATE, "管理员重启", ocr_card)
        self.relaunch_admin_btn.setToolTip("提权后可启用全自动翻页")
        self.relaunch_admin_btn.clicked.connect(self._on_relaunch_admin)
        self.admin_badge_lbl = CaptionLabel("✓ 管理员", ocr_card)
        self.admin_badge_lbl.setStyleSheet("color: #34D399; font-weight: 600;")
        is_admin = is_current_process_elevated()
        self.relaunch_admin_btn.setVisible(not is_admin)
        self.admin_badge_lbl.setVisible(is_admin)
        o_cfg.addWidget(self.relaunch_admin_btn)
        o_cfg.addWidget(self.admin_badge_lbl)
        o_cfg.addStretch(1)
        o_layout.addLayout(o_cfg)

        o_btns = QHBoxLayout()
        o_btns.setSpacing(10)
        self.ocr_watch_btn = PrimaryPushButton(FluentIcon.SYNC, "手动翻页监听", ocr_card)
        self.ocr_watch_btn.setToolTip("免管理员：在游戏内手动翻页自动抓拍，Esc 或点完成入库")
        self.ocr_watch_btn.clicked.connect(self._on_start_ocr_watch)
        o_btns.addWidget(self.ocr_watch_btn)

        self.ocr_auto_btn = PushButton(FluentIcon.CAMERA, "自动翻页", ocr_card)
        self.ocr_auto_btn.setToolTip("自动点击下一页连续识别，Esc 或移鼠可随时中止")
        self.ocr_auto_btn.clicked.connect(self._on_start_ocr_auto)
        o_btns.addWidget(self.ocr_auto_btn)

        self.ocr_single_btn = PushButton(FluentIcon.PHOTO, "单页识别", ocr_card)
        self.ocr_single_btn.clicked.connect(self._on_start_ocr_single)
        o_btns.addWidget(self.ocr_single_btn)

        self.ocr_files_btn = PushButton(FluentIcon.FOLDER_ADD, "导入截图", ocr_card)
        self.ocr_files_btn.clicked.connect(self._on_pick_ocr_screenshots)
        o_btns.addWidget(self.ocr_files_btn)

        self.ocr_finish_btn = PushButton(FluentIcon.ACCEPT, "完成入库", ocr_card)
        self.ocr_finish_btn.setEnabled(False)
        self.ocr_finish_btn.clicked.connect(self._on_finish_ocr_watch)
        o_btns.addWidget(self.ocr_finish_btn)

        self.ocr_cancel_btn = PushButton(FluentIcon.CLOSE, "取消", ocr_card)
        self.ocr_cancel_btn.setEnabled(False)
        self.ocr_cancel_btn.clicked.connect(self._on_cancel_ocr)
        o_btns.addWidget(self.ocr_cancel_btn)
        o_btns.addStretch(1)
        o_layout.addLayout(o_btns)

        self.ocr_status_lbl = CaptionLabel("就绪 · 支持直接拖入游戏截图", ocr_card)
        self.ocr_status_lbl.setWordWrap(True)
        self.ocr_status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        o_layout.addWidget(self.ocr_status_lbl)
        root.addWidget(ocr_card)

        # 卡片 2：实时采集日志
        log_card = CardWidget(container)
        l_layout = QVBoxLayout(log_card)
        l_layout.setContentsMargins(20, 14, 20, 16)
        l_layout.setSpacing(10)

        self.log_view = PlainTextEdit(log_card)
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(260)
        self.log_view.setPlaceholderText("等待采集…")

        l_head = QHBoxLayout()
        l_head.addWidget(SubtitleLabel("日志", log_card))
        l_head.addStretch(1)
        clear_btn = PushButton("清空", log_card)
        clear_btn.clicked.connect(self.log_view.clear)
        l_head.addWidget(clear_btn)
        l_layout.addLayout(l_head)

        self.progress_bar = IndeterminateProgressBar(log_card)
        self.progress_bar.stop()
        self.progress_bar.setVisible(False)
        l_layout.addWidget(self.progress_bar)
        l_layout.addWidget(self.log_view)
        root.addWidget(log_card, stretch=1)

    # -------------------------------------------------------------------------
    # 拖放游戏截图支持
    # -------------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    path = Path(url.toLocalFile())
                    if (
                        not path.is_symlink()
                        and path.is_file()
                        and path.suffix.lower() in SUPPORTED_SCREENSHOT_EXTENSIONS
                    ):
                        event.acceptProposedAction()
                        return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            event.ignore()
            return
        img_files: list[Path] = []
        for url in mime.urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if (
                    not path.is_symlink()
                    and path.is_file()
                    and path.suffix.lower() in SUPPORTED_SCREENSHOT_EXTENSIONS
                ):
                    img_files.append(path)
        if img_files:
            event.acceptProposedAction()
            self._start_ocr_worker(mode="ocr_files", image_paths=img_files)
            return
        event.ignore()

    # -------------------------------------------------------------------------
    # 线程生命周期与状态切换
    # -------------------------------------------------------------------------

    def _append_log(self, msg: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{now}] {msg}")

    def _is_worker_running(self) -> bool:
        return self._ocr_worker is not None and self._ocr_worker.isRunning()

    def _set_busy(
        self,
        busy: bool,
        *,
        cancellable: bool = False,
        finishable: bool = False,
    ) -> None:
        self.ocr_auto_btn.setEnabled(not busy)
        self.ocr_watch_btn.setEnabled(not busy)
        self.ocr_single_btn.setEnabled(not busy)
        self.ocr_files_btn.setEnabled(not busy)
        self.detect_game_btn.setEnabled(not busy)
        self.relaunch_admin_btn.setEnabled(not busy)
        self.ocr_cancel_btn.setEnabled(busy and cancellable)
        self.ocr_finish_btn.setEnabled(busy and finishable)
        self.progress_bar.setVisible(busy)
        if busy:
            self.progress_bar.start()
        else:
            self.progress_bar.stop()

    def shutdown_workers(self, timeout_ms: int = 3000) -> None:
        """关闭主窗口前安全终止后台 OCR 线程。"""
        if self._ocr_worker is not None:
            with contextlib.suppress(RuntimeError):
                self._ocr_worker.progress_signal.disconnect(self._on_ocr_progress)
                self._ocr_worker.finished_signal.disconnect(self._on_ocr_finished)
                self._ocr_worker.error_signal.disconnect(self._on_ocr_error)
            if self._ocr_worker.isRunning():
                self._ocr_worker.cancel()
                self._ocr_worker.wait(timeout_ms)
            self._ocr_worker = None

    # -------------------------------------------------------------------------
    # 离线视觉 OCR 采集操作
    # -------------------------------------------------------------------------

    def _selected_ocr_override_pool(self) -> PoolType | None:
        data = self.ocr_pool_combo.currentData()
        return data if isinstance(data, PoolType) else None

    def _selected_ocr_settle_sec(self) -> float:
        data = self.ocr_speed_combo.currentData()
        return float(data) if isinstance(data, (int, float)) else 0.28

    def _build_recent_records_snapshot(
        self,
        *,
        limit_per_pool: int = 50,
    ) -> tuple[
        dict[PoolType, list[ExistingRecordBrief]],
        dict[str, dict[PoolType, list[ExistingRecordBrief]]],
    ]:
        """在主线程构建各账号各卡池最近记录摘要，供 OCR 增量早停线程安全比对。"""
        by_uid: dict[str, dict[PoolType, list[ExistingRecordBrief]]] = {}
        current_acc = self.state.current_account
        current_map: dict[PoolType, list[ExistingRecordBrief]] = {}

        for acc in self.state.list_accounts():
            pool_map: dict[PoolType, list[ExistingRecordBrief]] = {}
            for pt in PoolType:
                recs = self.state.db.list_records(
                    RecordFilter(account_id=acc.id, pool_type=pt, limit=limit_per_pool),
                    ascending=False,
                )
                if recs:
                    pool_map[pt] = [
                        (r.pulled_at, r.item_name, r.rarity, r.seq_in_batch) for r in recs
                    ]
            by_uid[acc.uid] = pool_map
            if acc.id == current_acc.id:
                current_map = pool_map
        return current_map, by_uid

    def _on_detect_game_window(self) -> None:
        try:
            win = Win32WindowController().find_window()
        except Exception as exc:
            self.ocr_status_lbl.setText(f"探测失败：{exc}")
            self._append_log(f"窗口探测失败：{exc}")
            return

        if win is None:
            msg = "未检测到游戏窗口（xtlr.exe）"
            self.ocr_status_lbl.setText(msg)
            self._append_log(msg)
            return

        size_hint = f"{win.width}×{win.height}" if win.width > 0 else "已最小化"
        if win.is_elevated and not is_current_process_elevated():
            msg = (
                f"已定位 {win.process_name} ({size_hint} · 管理员)："
                "请点「管理员重启」或用「手动翻页监听」"
            )
        else:
            msg = f"已定位 {win.process_name} ({size_hint})，就绪"
        self.ocr_status_lbl.setText(msg)
        self._append_log(msg)

    def _on_relaunch_admin(self) -> None:
        if self._is_worker_running():
            return
        if relaunch_as_administrator():
            self._append_log("正在以管理员权限重启…")
            top_win = self.window()
            if top_win is not None:
                top_win.close()
        else:
            self._append_log("已取消管理员重启")
            InfoBar.info(
                title="已取消重启",
                content="可直接使用「手动翻页监听」",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )

    def _start_ocr_worker(
        self,
        *,
        mode: str,
        image_paths: Sequence[Path] = (),
    ) -> None:
        if self._is_worker_running():
            return
        current_map, by_uid = self._build_recent_records_snapshot()
        override_pool = self._selected_ocr_override_pool()
        fallback_pool = override_pool or PoolType.LIMITED_TREKKER

        worker = OcrSyncWorker(
            config=self.state.config,
            mode=mode,
            override_pool_type=override_pool,
            fallback_pool_type=fallback_pool,
            incremental=self.ocr_incremental_switch.isChecked(),
            existing_recent_records=current_map,
            existing_recent_by_uid=by_uid,
            max_pages=int(self.ocr_max_pages_spin.value()),
            click_settle_sec=self._selected_ocr_settle_sec(),
            image_paths=image_paths,
            default_region=self.state.current_account.region,
        )
        worker.progress_signal.connect(self._on_ocr_progress)
        worker.finished_signal.connect(self._on_ocr_finished)
        worker.error_signal.connect(self._on_ocr_error)
        worker.finished.connect(worker.deleteLater)
        self._ocr_worker = worker
        self._set_busy(
            True,
            cancellable=(mode != "ocr_files"),
            finishable=(mode == "ocr_watch"),
        )
        worker.start()

    def _on_start_ocr_watch(self) -> None:
        self._append_log("启动手动翻页监听（翻完按 Esc 或点「完成入库」）")
        self._start_ocr_worker(mode="ocr_watch")

    def _on_start_ocr_auto(self) -> None:
        try:
            ctrl = Win32WindowController()
            win = ctrl.find_window()
            if win is not None:
                if win.is_elevated and not is_current_process_elevated():
                    msg = (
                        f"{win.process_name} 以管理员运行，"
                        "请先点「管理员重启」或用「手动翻页监听」"
                    )
                    self.ocr_status_lbl.setText(msg)
                    self._append_log(msg)
                    InfoBar.warning(
                        title="需要管理员权限",
                        content="请点「管理员重启」，或改用「手动翻页监听」",
                        isClosable=True,
                        position=InfoBarPosition.TOP_RIGHT,
                        duration=4500,
                        parent=self.window(),
                    )
                    return
                ctrl.activate_window(win.hwnd, settle_sec=0.15)
        except Exception:
            pass

        self._append_log("启动自动翻页识别（按 Esc 或移鼠中止）")
        self._start_ocr_worker(mode="ocr_auto")

    def _on_finish_ocr_watch(self) -> None:
        if self._ocr_worker is not None and self._ocr_worker.isRunning():
            self._ocr_worker.request_finish()
            self.ocr_finish_btn.setEnabled(False)
            self._append_log("正在完成入库…")

    def _on_start_ocr_single(self) -> None:
        self._append_log("启动单页识别…")
        self._start_ocr_worker(mode="ocr_single")

    def _on_pick_ocr_screenshots(self) -> None:
        file_paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择游戏截图",
            str(self.state.paths.exports_dir),
            "图片 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if file_paths:
            self._append_log(f"开始识别 {len(file_paths)} 张截图…")
            self._start_ocr_worker(mode="ocr_files", image_paths=[Path(p) for p in file_paths])

    def _on_cancel_ocr(self) -> None:
        if self._ocr_worker is not None and self._ocr_worker.isRunning():
            self._ocr_worker.cancel()
            self.ocr_cancel_btn.setEnabled(False)
            self._append_log("正在取消…")

    def _on_ocr_progress(self, progress: SyncProgress) -> None:
        self._append_log(progress.message)
        self.ocr_status_lbl.setText(progress.message)

    def _on_ocr_finished(self, payload: CollectedPayload) -> None:
        self._ocr_worker = None
        self._set_busy(False)
        top_win = self.window()
        if top_win is not None:
            top_win.raise_()
            top_win.activateWindow()

        try:
            res = self.state.persist_payload(payload, use_current_account=payload.uid is None)
        except Exception as exc:
            self._append_log(f"入库失败：{exc}")
            InfoBar.error(
                title="入库失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )
            return

        early_tag = " · 增量早停" if res.early_stopped_pools else ""
        masked_uid = mask_uid_for_log(res.account.uid)
        summary = (
            f"完成 · UID {masked_uid} · 识别 {res.total_fetched} · "
            f"新增 {res.inserted} · 跳过 {res.skipped_duplicates}{early_tag}"
        )
        self.ocr_status_lbl.setText(summary)
        self._append_log(summary)
        if res.total_fetched == 0 and res.early_stopped_pools:
            InfoBar.info(
                title="已是最新（增量早停）",
                content="补扫历史页请先关闭「增量早停」",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )
            return
        InfoBar.success(
            title="采集完成",
            content=html_escape(f"新增 {res.inserted} 条 · 跳过 {res.skipped_duplicates} 条"),
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
            parent=self.window(),
        )

    def _on_ocr_error(self, message: str) -> None:
        self._ocr_worker = None
        self._set_busy(False)
        top_win = self.window()
        if top_win is not None:
            top_win.raise_()
            top_win.activateWindow()
        self.ocr_status_lbl.setText(message)
        self._append_log(f"已停止：{message}")
        InfoBar.warning(
            title="识别已停止",
            content=html_escape(message),
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self.window(),
        )
