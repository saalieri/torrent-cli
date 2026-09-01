from __future__ import annotations

from pathlib import Path

from torrent_cli import config


def test_data_directory_override_controls_database_and_log_paths(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "custom-state"
    monkeypatch.setenv("TORRENT_CLI_DATA_DIR", str(root))
    assert config.get_app_data_directory() == root.resolve()
    assert config.get_database_path() == (root / "data" / "torrent.db").resolve()
    assert config.get_log_path() == (root / "logs" / "torrent.log").resolve()


def test_default_data_directory_uses_platformdirs(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("TORRENT_CLI_DATA_DIR", raising=False)
    monkeypatch.setattr(config, "user_data_dir", lambda *args, **kwargs: str(tmp_path / "platform"))
    assert config.get_app_data_directory() == (tmp_path / "platform").resolve()
