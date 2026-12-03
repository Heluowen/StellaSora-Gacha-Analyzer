"""抽卡采集中心页面：一键读缓存同步、手动粘贴 URL 拉取、SSGF/CSV 导入导出与实时日志。"""

from __future__ import annotations

import contextlib
from datetime import datetime
from html import escape as html_escape
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PasswordLineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from stella_gacha.collectors.base import CollectedPayload, SyncProgress
from stella_gacha.collectors.cache_extractor import CacheUrlExtractor
from stella_gacha.collectors.file_io import (
    export_csv,
    export_ssgf_json,
)
from stella_gacha.models.schema import PoolType
from stella_gacha.paths import sanitize_filename_token
from stella_gacha.ui.state import AppState
from stella_gacha.ui.widgets.starlight_art import StepGuideBanner
from stella_gacha.ui.workers import FileImportWorker, HttpSyncWorker


class CollectorInterface(ScrollArea):
    """缓存明文提取、手动 URL 拉取与文件导入导出中心。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._worker: HttpSyncWorker | None = None
        self._import_worker: FileImportWorker | None = None
        self.setObjectName("collector_interface")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.enableTransparentBackground()

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(32, 24, 32, 28)
        root.setSpacing(18)

        root.addWidget(TitleLabel("抽卡记录采集中心", container))
        root.addWidget(StepGuideBanner(container))

        # 卡片 1：缓存一键同步
        cache_card = CardWidget(container)
        c_layout = QVBoxLayout(cache_card)
        c_layout.setContentsMargins(22, 18, 22, 18)
        c_layout.setSpacing(12)

        c_head = QHBoxLayout()
        c_head.addWidget(SubtitleLabel("方式一：一键扫描游戏缓存并同步", cache_card))
        c_head.addStretch(1)
        c_head.addWidget(BodyLabel("增量早停模式", cache_card))
        self.incremental_switch = SwitchButton(cache_card)
        self.incremental_switch.setChecked(True)
        c_head.addWidget(self.incremental_switch)
        c_layout.addLayout(c_head)

        dir_row = QHBoxLayout()
        self.game_dir_edit = LineEdit(cache_card)
        self.game_dir_edit.setPlaceholderText("可选：手动指定《星塔旅人》安装目录（留空则自动从游戏日志探测）")
        saved_dir = self.state.get_saved_game_dir()
        if saved_dir is not None:
            self.game_dir_edit.setText(str(saved_dir))
        dir_row.addWidget(self.game_dir_edit, stretch=1)

        self.browse_dir_btn = PushButton(FluentIcon.FOLDER, "选择目录", cache_card)
        self.browse_dir_btn.clicked.connect(self._on_browse_game_dir)
        dir_row.addWidget(self.browse_dir_btn)

        self.probe_btn = PushButton(FluentIcon.SEARCH, "探测缓存状态", cache_card)
        self.probe_btn.clicked.connect(self._on_probe_cache)
        dir_row.addWidget(self.probe_btn)
        c_layout.addLayout(dir_row)

        self.cache_status_lbl = CaptionLabel(
            "提示：请先启动游戏并打开一次「招募记录」页面以刷新本地缓存。",
            cache_card,
        )
        self.cache_status_lbl.setTextFormat(Qt.TextFormat.PlainText)
        c_layout.addWidget(self.cache_status_lbl)

        btn_row = QHBoxLayout()
        self.sync_cache_btn = PrimaryPushButton(FluentIcon.SYNC, "一键读取缓存并同步", cache_card)
        self.sync_cache_btn.clicked.connect(self._on_start_cache_sync)
        btn_row.addWidget(self.sync_cache_btn)

        self.cancel_btn = PushButton(FluentIcon.CLOSE, "取消同步", cache_card)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._on_cancel_sync)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addStretch(1)
        c_layout.addLayout(btn_row)
        root.addWidget(cache_card)

        # 卡片 2：手动粘贴链接拉取
        url_card = CardWidget(container)
        u_layout = QVBoxLayout(url_card)
        u_layout.setContentsMargins(22, 18, 22, 18)
        u_layout.setSpacing(10)
        u_layout.addWidget(SubtitleLabel("方式二：手动粘贴抽卡记录链接（URL）", url_card))

        url_row = QHBoxLayout()
        self.url_input = PasswordLineEdit(url_card)
        self.url_input.setPlaceholderText(
            "粘贴含 authkey / token 的完整招募历史链接（自动脱敏保护）"
        )
        url_row.addWidget(self.url_input, stretch=1)

        self.sync_url_btn = PrimaryPushButton(FluentIcon.GLOBE, "立即拉取", url_card)
        self.sync_url_btn.clicked.connect(self._on_start_url_sync)
        url_row.addWidget(self.sync_url_btn)
        u_layout.addLayout(url_row)
        root.addWidget(url_card)

        # 卡片 3：本地文件导入与导出
        io_card = CardWidget(container)
        io_layout = QVBoxLayout(io_card)
        io_layout.setContentsMargins(22, 18, 22, 18)
        io_layout.setSpacing(12)
        io_layout.addWidget(
            SubtitleLabel("方式三：本地档案导入与导出（SSGF JSON / Excel CSV）", io_card)
        )

        io_btns = QHBoxLayout()
        io_btns.setSpacing(12)
        self.import_ssgf_btn = PushButton(FluentIcon.FOLDER_ADD, "导入 SSGF JSON", io_card)
        self.import_ssgf_btn.clicked.connect(self._on_import_ssgf)
        io_btns.addWidget(self.import_ssgf_btn)

        self.import_csv_btn = PushButton(FluentIcon.DOCUMENT, "导入 CSV", io_card)
        self.import_csv_btn.clicked.connect(self._on_import_csv)
        io_btns.addWidget(self.import_csv_btn)

        self.export_ssgf_btn = PushButton(FluentIcon.SAVE, "导出 SSGF JSON", io_card)
        self.export_ssgf_btn.clicked.connect(self._on_export_ssgf)
        io_btns.addWidget(self.export_ssgf_btn)

        self.export_csv_btn = PushButton(FluentIcon.SHARE, "导出 Excel CSV", io_card)
        self.export_csv_btn.clicked.connect(self._on_export_csv)
        io_btns.addWidget(self.export_csv_btn)

        self.import_sample_btn = PushButton(FluentIcon.PLAY, "一键导入示例档案", io_card)
        self.import_sample_btn.clicked.connect(self._on_import_sample)
        io_btns.addWidget(self.import_sample_btn)
        io_btns.addStretch(1)
        io_layout.addLayout(io_btns)
        root.addWidget(io_card)

        # 卡片 4：实时进度与脱敏日志区
        log_card = CardWidget(container)
        l_layout = QVBoxLayout(log_card)
        l_layout.setContentsMargins(22, 16, 22, 16)
        l_layout.setSpacing(10)

        self.log_view = PlainTextEdit(log_card)
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(170)
        self.log_view.setPlaceholderText("同步过程、分页拉取状态与去重统计将实时显示在此处…")

        l_head = QHBoxLayout()
        l_head.addWidget(SubtitleLabel("实时同步日志", log_card))
        l_head.addStretch(1)
        clear_btn = PushButton("清空日志", log_card)
        clear_btn.clicked.connect(self.log_view.clear)
        l_head.addWidget(clear_btn)
        l_layout.addLayout(l_head)

        self.progress_bar = IndeterminateProgressBar(log_card)
        self.progress_bar.stop()
        self.progress_bar.setVisible(False)
        l_layout.addWidget(self.progress_bar)
        l_layout.addWidget(self.log_view)
        root.addWidget(log_card)
        root.addStretch(1)

    def _append_log(self, msg: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{now}] {msg}")

    def _is_any_worker_running(self) -> bool:
        return (self._worker is not None and self._worker.isRunning()) or (
            self._import_worker is not None and self._import_worker.isRunning()
        )

    def _set_busy(self, busy: bool, *, cancellable: bool = False) -> None:
        self.sync_cache_btn.setEnabled(not busy)
        self.sync_url_btn.setEnabled(not busy)
        self.import_ssgf_btn.setEnabled(not busy)
        self.import_csv_btn.setEnabled(not busy)
        self.import_sample_btn.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy and cancellable)
        self.progress_bar.setVisible(busy)
        if busy:
            self.progress_bar.start()
        else:
            self.progress_bar.stop()

    def shutdown_workers(self, timeout_ms: int = 3000) -> None:
        """在主窗口关闭前安全取消并等待所有后台工作线程退出，防止崩溃或访问已关库。"""
        if self._worker is not None:
            with contextlib.suppress(RuntimeError):
                self._worker.progress_signal.disconnect(self._on_worker_progress)
                self._worker.finished_signal.disconnect(self._on_worker_finished)
                self._worker.error_signal.disconnect(self._on_worker_error)
            if self._worker.isRunning():
                self._worker.cancel()
                self._worker.wait(timeout_ms)
            self._worker = None
        if self._import_worker is not None:
            with contextlib.suppress(RuntimeError):
                self._import_worker.finished_signal.disconnect(self._on_file_import_finished)
                self._import_worker.error_signal.disconnect(self._on_file_import_error)
            if self._import_worker.isRunning():
                self._import_worker.requestInterruption()
                self._import_worker.wait(timeout_ms)
            self._import_worker = None

    def _on_browse_game_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择《星塔旅人》游戏安装目录")
        if folder:
            self.game_dir_edit.setText(folder)
            self.state.set_saved_game_dir(Path(folder))
            self._on_probe_cache()

    def _on_probe_cache(self) -> None:
        raw_dir = self.game_dir_edit.text().strip()
        custom_dir = Path(raw_dir) if raw_dir else None
        if custom_dir is not None:
            self.state.set_saved_game_dir(custom_dir)

        extractor = CacheUrlExtractor(self.state.config.api_profile)
        files = extractor.discover_cache_files(custom_game_dir=custom_dir)
        if files:
            self.cache_status_lbl.setText(
                f"已探测到 {len(files)} 个候选缓存文件，最新：{files[0]}"
            )
            self._append_log(f"缓存探测命中 {len(files)} 个文件（最新：{files[0]}）")
        else:
            self.cache_status_lbl.setText(
                "暂未探测到缓存文件：请先打开游戏并进入「招募记录」页，或手动指定目录。"
            )
            self._append_log("未在配置路径中探测到缓存文件。")

    def _build_existing_maps(self) -> tuple[dict[PoolType, set[str]], dict[PoolType, set[str]]]:
        acc_id = self.state.current_account.id
        remote_map = {
            pt: self.state.db.get_existing_remote_ids(acc_id, pool_type=pt) for pt in PoolType
        }
        hash_map = {
            pt: self.state.db.get_existing_hashes(acc_id, pool_type=pt) for pt in PoolType
        }
        return remote_map, hash_map

    def _start_worker(self, mode: str, manual_url: str = "") -> None:
        if self._is_any_worker_running():
            return
        raw_dir = self.game_dir_edit.text().strip()
        custom_dir = Path(raw_dir) if raw_dir else None
        if custom_dir is not None:
            self.state.set_saved_game_dir(custom_dir)

        incremental = self.incremental_switch.isChecked()
        remote_map, hash_map = self._build_existing_maps()
        current_acc = self.state.current_account

        worker = HttpSyncWorker(
            config=self.state.config,
            mode=mode,
            manual_url=manual_url,
            custom_game_dir=custom_dir,
            incremental=incremental,
            existing_remote_ids=remote_map,
            existing_hashes=hash_map,
            account_id_for_hash=current_acc.id,
            expected_uid=current_acc.uid,
        )
        worker.progress_signal.connect(self._on_worker_progress)
        worker.finished_signal.connect(self._on_worker_finished)
        worker.error_signal.connect(self._on_worker_error)
        worker.finished.connect(worker.deleteLater)
        self._worker = worker
        self._set_busy(True, cancellable=True)
        worker.start()

    def _on_start_cache_sync(self) -> None:
        self._append_log("开始执行一键缓存明文提取与 HTTP 同步…")
        self._start_worker(mode="cache")

    def _on_start_url_sync(self) -> None:
        raw_url = self.url_input.text().strip()
        if not raw_url:
            InfoBar.warning(
                title="请先粘贴链接",
                content="输入框不能为空，请粘贴有效的招募记录 URL。",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000,
                parent=self.window(),
            )
            return
        # 立即清空输入框，避免含 authkey 的明文凭据长期滞留于内存控件
        self.url_input.clear()
        self._append_log("开始通过手动粘贴的脱敏链接执行 HTTP 分页拉取…")
        self._start_worker(mode="manual_url", manual_url=raw_url)

    def _on_cancel_sync(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.cancel_btn.setEnabled(False)
            self._append_log("已请求取消当前同步任务…")

    def _on_worker_progress(self, progress: SyncProgress) -> None:
        self._append_log(progress.message)

    def _on_worker_finished(self, payload: CollectedPayload) -> None:
        self._worker = None
        self._set_busy(False)
        try:
            res = self.state.persist_payload(payload, use_current_account=payload.uid is None)
        except Exception as exc:
            self._append_log(f"入库失败：{exc}")
            InfoBar.error(
                title="同步入库失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
                parent=self.window(),
            )
            return
        self._append_log(
            f"入库完成！账号：{res.account.nickname}（UID {res.account.uid}） | "
            f"拉取 {res.total_fetched} 条，新增 {res.inserted} 条，"
            f"去重跳过 {res.skipped_duplicates} 条。"
        )
        InfoBar.success(
            title="抽卡记录同步完成",
            content=f"新增 {res.inserted} 条记录，跳过重复 {res.skipped_duplicates} 条。",
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self.window(),
        )

    def _on_worker_error(self, message: str) -> None:
        self._worker = None
        self._set_busy(False)
        self._append_log(f"同步失败：{message}")
        InfoBar.error(
            title="同步未完成",
            content=html_escape(message),
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000,
            parent=self.window(),
        )

    def _start_file_import(self, file_path: Path, file_format: str) -> None:
        if self._is_any_worker_running():
            return
        self._append_log(f"正在后台解析文件：{file_path.name}…")
        worker = FileImportWorker(
            file_path=file_path,
            file_format=file_format,
            config=self.state.config,
        )
        worker.finished_signal.connect(self._on_file_import_finished)
        worker.error_signal.connect(self._on_file_import_error)
        worker.finished.connect(worker.deleteLater)
        self._import_worker = worker
        self._set_busy(True, cancellable=False)
        worker.start()

    def _on_file_import_finished(
        self,
        payload: CollectedPayload,
        use_current_account: bool,
        label: str,
    ) -> None:
        self._import_worker = None
        self._set_busy(False)
        try:
            res = self.state.persist_payload(payload, use_current_account=use_current_account)
        except Exception as exc:
            self._append_log(f"文件入库失败：{exc}")
            InfoBar.error(
                title="文件入库失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )
            return
        self._append_log(
            f"已导入 {label} -> 新增 {res.inserted} 条，跳过 {res.skipped_duplicates} 条。"
        )
        InfoBar.success(
            title="文件导入成功",
            content=html_escape(
                f"{label}：新增 {res.inserted} 条，去重跳过 {res.skipped_duplicates} 条。"
            ),
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
            parent=self.window(),
        )

    def _on_file_import_error(self, message: str) -> None:
        self._import_worker = None
        self._set_busy(False)
        self._append_log(f"文件导入失败：{message}")
        InfoBar.error(
            title="文件导入失败",
            content=html_escape(message),
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self.window(),
        )

    def _on_import_ssgf(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择 SSGF JSON 档案", str(self.state.paths.exports_dir), "JSON 文件 (*.json)"
        )
        if file_path:
            self._start_file_import(Path(file_path), "ssgf")

    def _on_import_csv(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择 CSV 抽卡记录文件", str(self.state.paths.exports_dir), "CSV 文件 (*.csv)"
        )
        if file_path:
            self._start_file_import(Path(file_path), "csv")

    def _on_export_ssgf(self) -> None:
        acc = self.state.current_account
        safe_uid = sanitize_filename_token(acc.uid)
        default_name = self.state.paths.exports_dir / f"stella_gacha_{safe_uid}.ssgf.json"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出 SSGF JSON", str(default_name), "JSON 文件 (*.json)"
        )
        if not out_path:
            return
        try:
            saved = export_ssgf_json(
                account=acc,
                records=self.state.current_records,
                output_path=out_path,
            )
            self._append_log(f"已导出 SSGF JSON 至：{saved}")
            InfoBar.success(
                title="导出成功",
                content=html_escape(f"已保存至 {saved.name}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            self._append_log(f"导出 SSGF JSON 失败：{exc}")
            InfoBar.error(
                title="导出失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )

    def _on_export_csv(self) -> None:
        acc = self.state.current_account
        safe_uid = sanitize_filename_token(acc.uid)
        default_name = self.state.paths.exports_dir / f"stella_gacha_{safe_uid}.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self, "导出 Excel CSV", str(default_name), "CSV 文件 (*.csv)"
        )
        if not out_path:
            return
        try:
            saved = export_csv(
                records=self.state.current_records,
                config=self.state.config,
                output_path=out_path,
            )
            self._append_log(f"已导出 Excel UTF-8-BOM CSV 至：{saved}")
            InfoBar.success(
                title="CSV 导出成功",
                content=html_escape(f"已保存至 {saved.name}"),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            self._append_log(f"导出 CSV 失败：{exc}")
            InfoBar.error(
                title="CSV 导出失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )

    def _on_import_sample(self) -> None:
        if self._is_any_worker_running():
            return
        try:
            res = self.state.import_sample_data()
            self._append_log(
                f"已导入内置示例档案（账号 {res.account.nickname}）："
                f"新增 {res.inserted} 条，跳过 {res.skipped_duplicates} 条。"
            )
            InfoBar.success(
                title="示例档案已就绪",
                content=f"新增 {res.inserted} 条，快去总览和欧非报告页看看吧！",
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500,
                parent=self.window(),
            )
        except Exception as exc:
            self._append_log(f"导入示例档案失败：{exc}")
            InfoBar.error(
                title="导入示例档案失败",
                content=html_escape(str(exc)),
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
                parent=self.window(),
            )
