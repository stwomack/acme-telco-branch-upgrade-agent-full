"""Runtime configuration read from the environment.

Every process (web app, Worker, telecom API, scripts and tests) loads the same
Settings so that addresses, ports and the data directory agree. Nothing here
runs inside Workflow code: Workflows receive resolved values in their input.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_TEMPORAL_ADDRESS = "localhost:7233"
DEFAULT_TEMPORAL_NAMESPACE = "default"
DEFAULT_TEMPORAL_UI_BASE_URL = "http://localhost:8233"
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "demo"
DEFAULT_WEB_PORT = 8800
DEFAULT_TELECOM_API_PORT = 8801
DEFAULT_WORKER_STATUS_PORT = 8802
DEFAULT_TASK_QUEUE = "branch-upgrade"
DEFAULT_WORKFLOW_ID_PREFIX = "case-"


class ConfigError(ValueError):
    """Raised when an environment value cannot be used."""


@dataclass(frozen=True)
class Settings:
    temporal_address: str
    temporal_namespace: str
    temporal_ui_base_url: str
    bind_host: str
    data_dir: Path
    web_port: int
    telecom_api_port: int
    worker_status_port: int
    task_queue: str
    workflow_id_prefix: str

    @property
    def web_url(self) -> str:
        return f"http://{self.bind_host}:{self.web_port}"

    @property
    def telecom_api_url(self) -> str:
        return f"http://{self.bind_host}:{self.telecom_api_port}"

    @property
    def worker_status_url(self) -> str:
        return f"http://{self.bind_host}:{self.worker_status_port}"

    def workflow_ui_url(self, workflow_id: str, run_id: str | None = None) -> str:
        base = self.temporal_ui_base_url.rstrip("/")
        url = f"{base}/namespaces/{self.temporal_namespace}/workflows/{workflow_id}"
        return f"{url}/{run_id}" if run_id else url


def _text(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name, "").strip()
    return value or default


def _port(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        port = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer port, got {raw!r}") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name} must be between 1 and 65535, got {port}")
    return port


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from env (defaults to os.environ)."""
    env = os.environ if env is None else env
    data_dir = Path(_text(env, "DATA_DIR", str(DEFAULT_DATA_DIR))).expanduser()
    if not data_dir.is_absolute():
        data_dir = PROJECT_ROOT / data_dir
    settings = Settings(
        temporal_address=_text(env, "TEMPORAL_ADDRESS", DEFAULT_TEMPORAL_ADDRESS),
        temporal_namespace=_text(env, "TEMPORAL_NAMESPACE", DEFAULT_TEMPORAL_NAMESPACE),
        temporal_ui_base_url=_text(env, "TEMPORAL_UI_BASE_URL", DEFAULT_TEMPORAL_UI_BASE_URL),
        bind_host=_text(env, "BIND_HOST", DEFAULT_BIND_HOST),
        data_dir=data_dir,
        web_port=_port(env, "WEB_PORT", DEFAULT_WEB_PORT),
        telecom_api_port=_port(env, "TELECOM_API_PORT", DEFAULT_TELECOM_API_PORT),
        worker_status_port=_port(env, "WORKER_STATUS_PORT", DEFAULT_WORKER_STATUS_PORT),
        task_queue=_text(env, "TASK_QUEUE", DEFAULT_TASK_QUEUE),
        workflow_id_prefix=_text(env, "WORKFLOW_ID_PREFIX", DEFAULT_WORKFLOW_ID_PREFIX),
    )
    ports = [settings.web_port, settings.telecom_api_port, settings.worker_status_port]
    if len(set(ports)) != len(ports):
        raise ConfigError(f"WEB_PORT, TELECOM_API_PORT and WORKER_STATUS_PORT must differ, got {ports}")
    return settings
