from pathlib import Path

import pytest

from shared.config import PROJECT_ROOT, ConfigError, load_settings


def test_defaults():
    s = load_settings({})
    assert s.temporal_address == "localhost:7233"
    assert s.temporal_namespace == "default"
    assert s.temporal_ui_base_url == "http://localhost:8233"
    assert s.bind_host == "127.0.0.1"
    assert s.data_dir == PROJECT_ROOT / "data" / "demo"
    assert (s.web_port, s.telecom_api_port, s.worker_status_port) == (8800, 8801, 8802)
    assert s.web_url == "http://127.0.0.1:8800"
    assert s.telecom_api_url == "http://127.0.0.1:8801"


def test_overrides(tmp_path: Path):
    s = load_settings(
        {
            "TEMPORAL_ADDRESS": "temporal.example:7300",
            "TEMPORAL_NAMESPACE": "demo-ns",
            "TEMPORAL_UI_BASE_URL": "http://ui.example:9000/",
            "BIND_HOST": "127.0.0.2",
            "DATA_DIR": str(tmp_path),
            "WEB_PORT": "9100",
            "TELECOM_API_PORT": "9101",
            "WORKER_STATUS_PORT": "9102",
            "TASK_QUEUE": "tq-test",
            "WORKFLOW_ID_PREFIX": "test-",
        }
    )
    assert s.temporal_address == "temporal.example:7300"
    assert s.temporal_namespace == "demo-ns"
    assert s.data_dir == tmp_path
    assert (s.web_port, s.telecom_api_port, s.worker_status_port) == (9100, 9101, 9102)
    assert s.bind_host == "127.0.0.2"
    assert s.task_queue == "tq-test"
    assert s.workflow_id_prefix == "test-"
    assert s.workflow_ui_url("case-1", "run-9") == "http://ui.example:9000/namespaces/demo-ns/workflows/case-1/run-9"


def test_blank_values_fall_back_to_defaults():
    s = load_settings({"TEMPORAL_ADDRESS": "  ", "WEB_PORT": ""})
    assert s.temporal_address == "localhost:7233"
    assert s.web_port == 8800


def test_relative_data_dir_resolves_under_project():
    assert load_settings({"DATA_DIR": "data/test-x"}).data_dir == PROJECT_ROOT / "data" / "test-x"


@pytest.mark.parametrize("value", ["abc", "0", "70000"])
def test_bad_port_rejected(value):
    with pytest.raises(ConfigError, match="WEB_PORT"):
        load_settings({"WEB_PORT": value})


def test_duplicate_ports_rejected():
    with pytest.raises(ConfigError, match="must differ"):
        load_settings({"WEB_PORT": "9000", "TELECOM_API_PORT": "9000"})
