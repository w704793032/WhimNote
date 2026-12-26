from dataclasses import dataclass

from .config import get_settings
from .db import now, read_conn, write_tx

FIELD_TO_KEY = {
    "base_url": "llm_base_url",
    "api_key": "llm_api_key",
    "model_fast": "llm_model_fast",
    "model_strong": "llm_model_strong",
    "model_vision": "llm_model_vision",
    "mock": "llm_mock",
    "supports_images": "llm_supports_images",
    "context_window": "llm_context_window",
}

SUMMARY_PREFERENCE_KEY = "summary_preference"
SUMMARY_PREFERENCE_MAX_CHARS = 2000
CONTEXT_WINDOW_MIN = 1024
CONTEXT_WINDOW_MAX = 1_000_000


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _db_overrides() -> dict[str, str]:
    with read_conn() as conn:
        rows = conn.execute("SELECT key, value FROM app_setting").fetchall()
    return {row["key"]: row["value"] for row in rows}


def _clamp_context_window(value: object, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    if number < CONTEXT_WINDOW_MIN or number > CONTEXT_WINDOW_MAX:
        return fallback
    return number


@dataclass
class LLMConfig:
    base_url: str
    api_key: str
    model_fast: str
    model_strong: str
    model_vision: str
    mock: bool
    supports_images: bool
    context_window: int = 64000

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model_fast and self.model_strong)


def get_summary_preference() -> str:
    """用户级总结偏好（只追加表达/关注重点规则，不改变 JSON 结构与事实约束）。"""
    override = _db_overrides().get(SUMMARY_PREFERENCE_KEY, "")
    return override.strip()[:SUMMARY_PREFERENCE_MAX_CHARS]


def update_summary_preference(value: object) -> str:
    text = str(value or "").strip()[:SUMMARY_PREFERENCE_MAX_CHARS]
    with write_tx() as conn:
        if text:
            conn.execute(
                "INSERT INTO app_setting (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (SUMMARY_PREFERENCE_KEY, text, now()),
            )
        else:
            conn.execute("DELETE FROM app_setting WHERE key = ?", (SUMMARY_PREFERENCE_KEY,))
    return text


def get_llm_config() -> LLMConfig:
    settings = get_settings()
    overrides = _db_overrides()

    def pick(key: str, fallback: str) -> str:
        value = overrides.get(key, "").strip()
        return value or fallback

    mock_raw = overrides.get("llm_mock")
    mock = _parse_bool(mock_raw) if mock_raw is not None else settings.llm_mock
    images_raw = overrides.get("llm_supports_images")
    supports_images = (
        _parse_bool(images_raw) if images_raw is not None else settings.llm_supports_images
    )
    context_window = _clamp_context_window(
        overrides.get("llm_context_window"), settings.llm_context_window
    )
    return LLMConfig(
        base_url=pick("llm_base_url", settings.llm_base_url).rstrip("/"),
        api_key=pick("llm_api_key", settings.llm_api_key),
        model_fast=pick("llm_model_fast", settings.llm_model_fast),
        model_strong=pick("llm_model_strong", settings.llm_model_strong),
        model_vision=pick("llm_model_vision", settings.llm_model_vision),
        mock=mock,
        supports_images=supports_images,
        context_window=context_window,
    )


def update_llm_config(payload: dict) -> LLMConfig:
    values: dict[str, str] = {}
    for field, key in FIELD_TO_KEY.items():
        if field not in payload:
            continue
        value = payload[field]
        if field == "api_key":
            if value is None or not str(value).strip():
                continue
            values[key] = str(value).strip()
        elif field in ("mock", "supports_images"):
            values[key] = "1" if bool(value) else "0"
        elif field == "context_window":
            number = int(value)
            if number < CONTEXT_WINDOW_MIN or number > CONTEXT_WINDOW_MAX:
                raise ValueError(f"上下文窗口需在 {CONTEXT_WINDOW_MIN}–{CONTEXT_WINDOW_MAX} 之间")
            values[key] = str(number)
        elif value is None:
            continue
        else:
            values[key] = str(value).strip()
    if "summary_preference" in payload:
        update_summary_preference(payload.get("summary_preference"))
    if values:
        with write_tx() as conn:
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO app_setting (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (key, value, now()),
                )
    return get_llm_config()


def _mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "****"
    return key[:4] + "****" + key[-4:]


def public_llm_config() -> dict:
    config = get_llm_config()
    settings = get_settings()
    return {
        "base_url": config.base_url,
        "api_key_masked": _mask_api_key(config.api_key),
        "has_api_key": bool(config.api_key),
        "model_fast": config.model_fast,
        "model_strong": config.model_strong,
        "model_vision": config.model_vision,
        "mock": config.mock,
        "supports_images": config.supports_images,
        "context_window": config.context_window,
        "min_summary_records": settings.min_summary_records,
        "summary_preference": get_summary_preference(),
    }