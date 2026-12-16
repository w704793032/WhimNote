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
}


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _db_overrides() -> dict[str, str]:
    with read_conn() as conn:
        rows = conn.execute("SELECT key, value FROM app_setting").fetchall()
    return {row["key"]: row["value"] for row in rows}


@dataclass
class LLMConfig:
    base_url: str
    api_key: str
    model_fast: str
    model_strong: str
    model_vision: str
    mock: bool
    supports_images: bool

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model_fast and self.model_strong)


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
    return LLMConfig(
        base_url=pick("llm_base_url", settings.llm_base_url).rstrip("/"),
        api_key=pick("llm_api_key", settings.llm_api_key),
        model_fast=pick("llm_model_fast", settings.llm_model_fast),
        model_strong=pick("llm_model_strong", settings.llm_model_strong),
        model_vision=pick("llm_model_vision", settings.llm_model_vision),
        mock=mock,
        supports_images=supports_images,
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
        elif value is None:
            continue
        else:
            values[key] = str(value).strip()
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
        "min_summary_records": settings.min_summary_records,
    }