from pathlib import Path

import pytest

from vangogh.common import config as config_mod


def test_server_gateway_url_loads_from_ini(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        """
[server]
host = 0.0.0.0
port = 8080
gateway_url = https://gateway.example.com
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("VANGOGH_CONFIG", str(cfg))
    config_mod.reset_config_cache()
    try:
        loaded = config_mod.get_config()
    finally:
        config_mod.reset_config_cache()

    assert loaded.server.gateway_url == "https://gateway.example.com"


def test_lark_notify_defaults_disabled() -> None:
    cfg = config_mod.LarkNotifyCfg()
    assert cfg.enabled is False
    assert cfg.fallback_open_ids == []
    assert cfg.admin_base_url == ""


def test_lark_notify_loads_from_ini(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.ini"
    cfg.write_text(
        """
[lark_notify]
enabled = true
fallback_open_ids = ou_aaa, ou_bbb,
admin_base_url = https://admin.example.com
send_timeout_sec = 3.5
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("VANGOGH_CONFIG", str(cfg))
    config_mod.reset_config_cache()
    try:
        loaded = config_mod.get_config()
    finally:
        config_mod.reset_config_cache()

    assert loaded.lark_notify.enabled is True
    assert loaded.lark_notify.fallback_open_ids == ["ou_aaa", "ou_bbb"]
    assert loaded.lark_notify.admin_base_url == "https://admin.example.com"
    assert loaded.lark_notify.send_timeout_sec == 3.5


def _load_from_ini(tmp_path: Path, monkeypatch, ini_text: str) -> config_mod.AppConfig:
    cfg = tmp_path / "config.ini"
    cfg.write_text(ini_text.strip(), encoding="utf-8")
    monkeypatch.setenv("VANGOGH_CONFIG", str(cfg))
    config_mod.reset_config_cache()
    try:
        return config_mod.get_config()
    finally:
        config_mod.reset_config_cache()


def test_data_source_sections_collected(tmp_path: Path, monkeypatch) -> None:
    loaded = _load_from_ini(
        tmp_path,
        monkeypatch,
        """
[data_source.example]
enabled = true
base_url = https://data-api.example.com/data-api/v1
api_key = rk_test
timeout_sec = 12.5
max_response_mb = 8

[data_source.other_src]
enabled = false
base_url = https://other.example.com/v1
""",
    )
    assert set(loaded.data_sources) == {"example", "other_src"}
    src = loaded.data_sources["example"]
    assert src.enabled is True
    assert src.base_url == "https://data-api.example.com/data-api/v1"
    assert src.resolve_api_key() == "rk_test"
    assert src.timeout_sec == 12.5
    assert src.max_response_mb == 8
    assert loaded.data_sources["other_src"].enabled is False
    assert src.auto_sync_interval_min == 60  # 缺省即开启自动同步


def test_data_source_auto_sync_interval(tmp_path: Path, monkeypatch) -> None:
    loaded = _load_from_ini(
        tmp_path,
        monkeypatch,
        """
[data_source.example]
enabled = true
base_url = https://data-api.example.com/data-api/v1
auto_sync_interval_min = 0
""",
    )
    assert loaded.data_sources["example"].auto_sync_interval_min == 0
    with pytest.raises(ValueError):
        config_mod.DataSourceCfg(auto_sync_interval_min=-1)


def test_data_source_absent_by_default(tmp_path: Path, monkeypatch) -> None:
    loaded = _load_from_ini(tmp_path, monkeypatch, "[server]\nport = 8089\n")
    assert loaded.data_sources == {}


def test_data_source_invalid_code_fails_fast(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="invalid data_source code"):
        _load_from_ini(
            tmp_path,
            monkeypatch,
            """
[data_source.Bad-Code]
enabled = true
""",
        )


def test_data_source_api_key_file(tmp_path: Path, monkeypatch) -> None:
    key_file = tmp_path / "remote.key"
    key_file.write_text("rk_from_file\n", encoding="utf-8")
    cfg = config_mod.DataSourceCfg(api_key="inline", api_key_file=str(key_file))
    assert cfg.resolve_api_key() == "rk_from_file"


def test_data_source_api_key_file_missing_raises(tmp_path: Path) -> None:
    # 与 platform_mysql 的静默回落坑刻意相反：文件缺失必须报错，不回落 api_key
    cfg = config_mod.DataSourceCfg(
        api_key="inline", api_key_file=str(tmp_path / "nope.key")
    )
    with pytest.raises(FileNotFoundError):
        cfg.resolve_api_key()


def test_business_engine_defaults_to_duckdb(tmp_path: Path, monkeypatch) -> None:
    """0.1.0 的配置没有 [business_db] 段，升级后照常用 DuckDB。"""
    loaded = _load_from_ini(
        tmp_path, monkeypatch, "[business_duckdb]\ndatabase = /x.duckdb\nrow_limit = 7\n"
    )
    assert loaded.business_db.engine == "duckdb"
    assert loaded.business_limits.row_limit == 7


def test_business_engine_mysql_uses_mysql_limits(tmp_path: Path, monkeypatch) -> None:
    loaded = _load_from_ini(
        tmp_path,
        monkeypatch,
        "[business_db]\nengine = mysql\n[business_duckdb]\nrow_limit = 7\n"
        "[business_mysql]\nhost = h\ndatabase = d\nrow_limit = 9\n",
    )
    assert loaded.business_limits is loaded.business_mysql
    assert loaded.business_limits.row_limit == 9


def test_mysql_section_without_engine_fails_fast(tmp_path: Path, monkeypatch) -> None:
    """只配了 [business_mysql] 却没选引擎：启动即报错，不让每次查询都 503。"""
    with pytest.raises(ValueError, match="engine = mysql"):
        _load_from_ini(tmp_path, monkeypatch, "[business_mysql]\nhost = h\n")


def test_unknown_business_engine_rejected(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(ValueError):
        _load_from_ini(tmp_path, monkeypatch, "[business_db]\nengine = oracle\n")


def test_data_source_unknown_dialect_fails_fast(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="未知的 sqlglot 方言"):
        _load_from_ini(tmp_path, monkeypatch, "[data_source.example]\ndialect = duckbd\n")
