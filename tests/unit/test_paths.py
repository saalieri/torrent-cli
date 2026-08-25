from pathlib import Path

import pytest

from torrent_cli.exceptions.torrent import InsufficientDiskSpaceError, OutputDirectoryError
from torrent_cli.utils.paths import ensure_disk_space, resolve_output_directory


def test_resolve_creates_relative_directory(tmp_path: Path) -> None:
    resolved = resolve_output_directory(tmp_path / "nested" / "downloads")
    assert resolved.is_absolute()
    assert resolved.is_dir()


def test_output_file_is_rejected(tmp_path: Path) -> None:
    file_path = tmp_path / "not-a-directory"
    file_path.write_text("x", encoding="utf-8")
    with pytest.raises(OutputDirectoryError):
        resolve_output_directory(file_path)


def test_disk_space_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("torrent_cli.utils.paths.shutil.disk_usage", lambda _: (100, 50, 10))
    with pytest.raises(InsufficientDiskSpaceError):
        ensure_disk_space(tmp_path, 11)
