from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from torrent_cli.models.source import TorrentSourceType


@dataclass(frozen=True)
class JobSubmission:
    source_type: TorrentSourceType
    source_value: str
    source_fingerprint: str
    output_path: Path
    submission_id: str | None = None


def prepare_job_submission(source_value: str, output_path: Path) -> JobSubmission:
    value = source_value.strip()
    if value.lower().startswith("magnet:?"):
        source_type = TorrentSourceType.MAGNET
        stored_value = value
        canonical = f"magnet:{value}"
    else:
        source_type = TorrentSourceType.FILE
        source_path = Path(value).expanduser().resolve(strict=False)
        stored_value = str(source_path)
        canonical = f"torrent_file:{os.path.normcase(stored_value)}"
    normalized_output = output_path.expanduser().resolve(strict=False)
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return JobSubmission(source_type, stored_value, fingerprint, normalized_output)
