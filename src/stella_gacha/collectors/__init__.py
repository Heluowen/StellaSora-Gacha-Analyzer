"""本地缓存明文提取、HTTP 分页采集、双重去重与 SSGF/CSV 导入导出模块。"""

from stella_gacha.collectors.base import (
    ApiResponseError,
    AuthExpiredError,
    BaseCollector,
    CacheNotFoundError,
    CollectedPayload,
    CollectorError,
    ProgressCallback,
    RateLimitError,
    RawPullRecord,
    SyncCancelledError,
    SyncPersistResult,
    SyncProgress,
)
from stella_gacha.collectors.cache_extractor import (
    MAX_CACHE_FILE_BYTES,
    CacheUrlExtractor,
    ExtractedUrlResult,
    extract_urls_from_bytes,
    mask_sensitive_url,
    normalize_and_validate_url,
    safe_read_locked_file,
    stream_extract_urls_from_file,
)
from stella_gacha.collectors.dedup import (
    assign_batch_sequences,
    enrich_raw_record,
    persist_collected_payload,
    prepare_and_dedup_records,
)
from stella_gacha.collectors.file_io import (
    export_csv,
    export_ssgf_json,
    import_csv,
    import_ssgf_json,
)
from stella_gacha.collectors.http_collector import (
    HttpGachaCollector,
    ResponseMapper,
    build_page_url,
    resolve_json_path,
)

__all__ = [
    "MAX_CACHE_FILE_BYTES",
    "ApiResponseError",
    "AuthExpiredError",
    "BaseCollector",
    "CacheNotFoundError",
    "CacheUrlExtractor",
    "CollectedPayload",
    "CollectorError",
    "ExtractedUrlResult",
    "HttpGachaCollector",
    "ProgressCallback",
    "RateLimitError",
    "RawPullRecord",
    "ResponseMapper",
    "SyncCancelledError",
    "SyncPersistResult",
    "SyncProgress",
    "assign_batch_sequences",
    "build_page_url",
    "enrich_raw_record",
    "export_csv",
    "export_ssgf_json",
    "extract_urls_from_bytes",
    "import_csv",
    "import_ssgf_json",
    "mask_sensitive_url",
    "normalize_and_validate_url",
    "persist_collected_payload",
    "prepare_and_dedup_records",
    "resolve_json_path",
    "safe_read_locked_file",
    "stream_extract_urls_from_file",
]
