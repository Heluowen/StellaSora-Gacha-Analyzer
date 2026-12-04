"""Qt 后台工作线程：离线视觉 OCR 识别执行器，防止阻塞桌面主事件循环。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from stella_gacha.collectors.base import SyncProgress
from stella_gacha.collectors.ocr_collector import (
    ExistingRecordBrief,
    OcrGachaCollector,
    import_gacha_screenshots,
)
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import PoolType, Region


class OcrSyncWorker(QThread):
    """后台执行《星塔旅人》离线视觉 OCR 识别（手动翻页监听 / 自动翻页 / 单页 / 截图）。"""

    progress_signal = Signal(object)  # SyncProgress
    finished_signal = Signal(object)  # CollectedPayload
    error_signal = Signal(str)

    def __init__(
        self,
        *,
        config: ConfigBundle,
        mode: str,
        override_pool_type: PoolType | None = None,
        fallback_pool_type: PoolType = PoolType.LIMITED_TREKKER,
        incremental: bool = True,
        existing_recent_records: Mapping[PoolType, Sequence[ExistingRecordBrief]] | None = None,
        existing_recent_by_uid: Mapping[str, Mapping[PoolType, Sequence[ExistingRecordBrief]]]
        | None = None,
        max_pages: int = 250,
        click_settle_sec: float = 0.28,
        image_paths: Sequence[Path] = (),
        default_region: Region = Region.CN,
    ) -> None:
        super().__init__()
        self._config = config
        self._mode = mode  # "ocr_watch" | "ocr_auto" | "ocr_single" | "ocr_files"
        self._override_pool_type = override_pool_type
        self._fallback_pool_type = fallback_pool_type
        self._incremental = incremental
        self._existing_recent_records = existing_recent_records
        self._existing_recent_by_uid = existing_recent_by_uid
        self._max_pages = max_pages
        self._click_settle_sec = click_settle_sec
        self._image_paths = [Path(p) for p in image_paths]
        self._default_region = default_region
        self._cancelled = False
        self._finish_requested = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()

    def request_finish(self) -> None:
        """在手动翻页监听模式下请求结束监听并保存已捕获的全部页面。"""
        self._finish_requested = True

    def _is_cancelled(self) -> bool:
        return self._cancelled or self.isInterruptionRequested()

    def _is_finish_requested(self) -> bool:
        return self._finish_requested

    def _on_progress(self, progress: SyncProgress) -> None:
        self.progress_signal.emit(progress)

    def run(self) -> None:
        try:
            if self._mode == "ocr_files":
                payload = import_gacha_screenshots(
                    self._image_paths,
                    config=self._config,
                    fallback_pool_type=self._fallback_pool_type,
                    override_pool_type=self._override_pool_type,
                    region=self._default_region,
                    on_progress=self._on_progress,
                )
            else:
                collector = OcrGachaCollector(
                    config=self._config,
                    auto_paginate=(self._mode == "ocr_auto"),
                    watch_manual_flip=(self._mode == "ocr_watch"),
                    fallback_pool_type=self._fallback_pool_type,
                    override_pool_type=self._override_pool_type,
                    incremental=self._incremental,
                    existing_recent_records=self._existing_recent_records,
                    existing_recent_by_uid=self._existing_recent_by_uid,
                    max_pages=self._max_pages,
                    click_settle_sec=self._click_settle_sec,
                    region=self._default_region,
                    cancel_check=self._is_cancelled,
                    finish_check=self._is_finish_requested,
                )
                payload = collector.collect(on_progress=self._on_progress)
            self.finished_signal.emit(payload)
        except Exception as exc:
            self.error_signal.emit(str(exc))
