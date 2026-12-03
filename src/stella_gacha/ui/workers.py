"""Qt 后台工作线程：防止 HTTP 网络拉取或大文件导入阻塞桌面主事件循环。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from stella_gacha.collectors.base import CollectedPayload, SyncProgress
from stella_gacha.collectors.file_io import import_csv, import_ssgf_json
from stella_gacha.collectors.http_collector import HttpGachaCollector
from stella_gacha.config_loader import ConfigBundle
from stella_gacha.models.schema import PoolType, RecordSource


class HttpSyncWorker(QThread):
    """后台执行本地缓存流式提取或手动 URL 分页 HTTP 拉取。"""

    progress_signal = Signal(object)  # SyncProgress
    finished_signal = Signal(object)  # CollectedPayload
    error_signal = Signal(str)

    def __init__(
        self,
        *,
        config: ConfigBundle,
        mode: str,
        manual_url: str = "",
        custom_game_dir: Path | None = None,
        custom_cache_file: Path | None = None,
        incremental: bool = True,
        existing_remote_ids: Mapping[PoolType, set[str]] | None = None,
        existing_hashes: Mapping[PoolType, set[str]] | None = None,
        account_id_for_hash: int | None = None,
        expected_uid: str | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._mode = mode  # "cache" | "manual_url"
        self._manual_url = manual_url
        self._custom_game_dir = custom_game_dir
        self._custom_cache_file = custom_cache_file
        self._incremental = incremental
        self._existing_remote_ids = existing_remote_ids
        self._existing_hashes = existing_hashes
        self._account_id_for_hash = account_id_for_hash
        self._expected_uid = expected_uid
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        self.requestInterruption()

    def _is_cancelled(self) -> bool:
        return self._cancelled or self.isInterruptionRequested()

    def _on_progress(self, progress: SyncProgress) -> None:
        self.progress_signal.emit(progress)

    def run(self) -> None:
        try:
            if self._mode == "cache":
                self._on_progress(
                    SyncProgress(stage="discover", message="正在扫描本地游戏日志与缓存目录…")
                )
                collector = HttpGachaCollector.from_local_cache(
                    config=self._config,
                    custom_game_dir=self._custom_game_dir,
                    custom_cache_file=self._custom_cache_file,
                    incremental=self._incremental,
                    existing_remote_ids=self._existing_remote_ids,
                    existing_hashes=self._existing_hashes,
                    account_id_for_hash=self._account_id_for_hash,
                    expected_uid=self._expected_uid,
                    cancel_check=self._is_cancelled,
                )
            else:
                collector = HttpGachaCollector(
                    config=self._config,
                    gacha_url=self._manual_url,
                    source=RecordSource.HTTP_MANUAL_URL,
                    incremental=self._incremental,
                    existing_remote_ids=self._existing_remote_ids,
                    existing_hashes=self._existing_hashes,
                    account_id_for_hash=self._account_id_for_hash,
                    expected_uid=self._expected_uid,
                    cancel_check=self._is_cancelled,
                )

            payload: CollectedPayload = collector.collect(on_progress=self._on_progress)
            self.finished_signal.emit(payload)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class FileImportWorker(QThread):
    """后台异步解析 SSGF JSON / CSV 文件，防止大文件导入卡顿 UI 主线程。"""

    finished_signal = Signal(object, bool, str)  # (CollectedPayload, use_current_account, label)
    error_signal = Signal(str)

    def __init__(
        self,
        *,
        file_path: Path,
        file_format: str,
        config: ConfigBundle,
    ) -> None:
        super().__init__()
        self._file_path = file_path
        self._file_format = file_format  # "ssgf" | "csv"
        self._config = config

    def run(self) -> None:
        try:
            if self._file_format == "ssgf":
                payload = import_ssgf_json(self._file_path)
                self.finished_signal.emit(payload, False, f"SSGF JSON（{self._file_path.name}）")
            else:
                payload = import_csv(self._file_path, self._config)
                self.finished_signal.emit(payload, True, f"CSV（{self._file_path.name}）")
        except Exception as exc:
            self.error_signal.emit(str(exc))
