import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="whimnote-test-"))
os.environ.update({
    "APP_ENV": "test",
    "APP_ACCESS_TOKEN": "test-token",
    "DATABASE_PATH": str(_TMP / "test.db"),
    "FILES_DIR": str(_TMP / "files"),
    "EXPORTS_DIR": str(_TMP / "exports"),
    "LLM_MOCK": "1",
    "LLM_SUPPORTS_IMAGES": "0",
    "LLM_BASE_URL": "http://127.0.0.1:9/v1",
    "LLM_API_KEY": "test-key-1234",
    "LLM_MODEL_FAST": "mock-fast",
    "LLM_MODEL_STRONG": "mock-strong",
    "MIN_SUMMARY_RECORDS": "3",
    "DEFAULT_AUTO_SUMMARY_SECONDS": "60",
    "JOBS_POLL_SECONDS": "0.05",
})

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def auth() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}