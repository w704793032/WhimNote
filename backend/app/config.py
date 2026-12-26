from functools import lru_cache
from pathlib import Path
import os

from dotenv import load_dotenv
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

APP_VERSION = "0.5.0"

# 自动总结间隔的可选值（秒）；0 表示不自动总结。
AUTO_SUMMARY_OPTIONS: tuple[int, ...] = (0, 30, 60, 120, 600)
AUTO_SUMMARY_DEFAULT_SECONDS = 60


def normalize_auto_summary_seconds(value: object) -> int:
    """把任意旧的自动总结间隔收敛到新的可选值（关闭/30/60/120/600 秒）。"""
    try:
        seconds = int(value or 0)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        return 0
    for option in AUTO_SUMMARY_OPTIONS:
        if option > 0 and seconds <= option:
            return option
    return AUTO_SUMMARY_OPTIONS[-1]


def _bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _abs_path(env_name: str, default_relative: str) -> str:
    raw = os.getenv(env_name, "").strip()
    path = Path(raw) if raw else ROOT / default_relative
    if not path.is_absolute():
        path = ROOT / path
    return str(path)


class Settings(BaseModel):
    app_env: str = os.getenv("APP_ENV", "development")
    app_host: str = os.getenv("APP_HOST", "127.0.0.1")
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    access_token: str = os.getenv("APP_ACCESS_TOKEN", "")

    database_path: str = _abs_path("DATABASE_PATH", "backend/data/whimnote.db")
    files_dir: str = _abs_path("FILES_DIR", "backend/data/files")
    exports_dir: str = _abs_path("EXPORTS_DIR", "backend/data/exports")

    llm_base_url: str = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY", "").strip()
    llm_model_fast: str = os.getenv("LLM_MODEL_FAST", "").strip()
    llm_model_strong: str = os.getenv("LLM_MODEL_STRONG", "").strip()
    llm_model_vision: str = os.getenv("LLM_MODEL_VISION", "").strip()
    llm_timeout_seconds: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "90"))
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "2048"))
    llm_max_tokens_final: int = int(os.getenv("LLM_MAX_TOKENS_FINAL", "6000"))
    llm_compose_max_tokens: int = int(os.getenv("LLM_COMPOSE_MAX_TOKENS", "8192"))
    llm_compose_timeout_seconds: float = float(os.getenv("LLM_COMPOSE_TIMEOUT_SECONDS", "150"))
    llm_mock: bool = _bool(os.getenv("LLM_MOCK", "0"))
    llm_supports_images: bool = _bool(os.getenv("LLM_SUPPORTS_IMAGES", "0"))
    llm_context_window: int = int(os.getenv("LLM_CONTEXT_WINDOW", "64000"))
    llm_max_retries: int = max(0, min(int(os.getenv("LLM_MAX_RETRIES", "2")), 5))
    llm_retry_base_seconds: float = float(os.getenv("LLM_RETRY_BASE_SECONDS", "0.5"))

    min_summary_records: int = int(os.getenv("MIN_SUMMARY_RECORDS", "3"))
    default_auto_summary_seconds: int = normalize_auto_summary_seconds(
        os.getenv("DEFAULT_AUTO_SUMMARY_SECONDS", str(AUTO_SUMMARY_DEFAULT_SECONDS))
    )
    jobs_poll_seconds: float = float(os.getenv("JOBS_POLL_SECONDS", "0.5"))
    max_upload_mb: int = int(os.getenv("MAX_UPLOAD_MB", "50"))

    # 分层总结（map-reduce）预算：按估算 token 控制单次输入；超预算自动分段/归并。
    summary_direct_max_tokens: int = int(os.getenv("SUMMARY_DIRECT_MAX_TOKENS", "8000"))
    summary_map_max_tokens: int = int(os.getenv("SUMMARY_MAP_MAX_TOKENS", "6000"))
    summary_reduce_max_tokens: int = int(os.getenv("SUMMARY_REDUCE_MAX_TOKENS", "12000"))
    summary_reduce_fanout: int = int(os.getenv("SUMMARY_REDUCE_FANOUT", "8"))

    # URL 剪藏与文档正文抽取。
    url_import_enabled: bool = _bool(os.getenv("URL_IMPORT_ENABLED", "1"))
    url_import_max_chars: int = int(os.getenv("URL_IMPORT_MAX_CHARS", "30000"))
    url_import_timeout_seconds: float = float(os.getenv("URL_IMPORT_TIMEOUT_SECONDS", "20"))
    url_import_max_mb: float = float(os.getenv("URL_IMPORT_MAX_MB", "3"))
    url_import_allow_private: bool = _bool(os.getenv("URL_IMPORT_ALLOW_PRIVATE", "0"))
    document_extract_max_mb: float = float(os.getenv("DOCUMENT_EXTRACT_MAX_MB", "20"))
    document_extract_max_chars: int = int(os.getenv("DOCUMENT_EXTRACT_MAX_CHARS", "50000"))
    import_max_mb: float = float(os.getenv("IMPORT_MAX_MB", "200"))
    sse_replay_size: int = int(os.getenv("SSE_REPLAY_SIZE", "500"))

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model_fast and self.llm_model_strong)

    def ensure_dirs(self) -> None:
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.files_dir).mkdir(parents=True, exist_ok=True)
        Path(self.exports_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings