from __future__ import annotations

import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IPC_PROTOCOL_VERSION = 2
MAX_IPC_MESSAGE_BYTES = 1_048_576
IPC_CAPABILITIES = frozenset({"background_downloads", "concurrent_downloads", "global_watch"})
HEALTH_STATES = Literal["healthy", "unhealthy", "unavailable", "starting"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IpcRequest(StrictModel):
    protocol_version: int
    request_id: UUID
    command: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)+$",
    )
    params: dict[str, Any] = Field(default_factory=dict)
    client_version: str = Field(min_length=1, max_length=32)

    @field_validator("params")
    @classmethod
    def params_must_be_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        # The transport is deliberately JSON-only.  Reject values such as
        # bytes, sets, NaN, and non-string keys before a request can enter the
        # daemon command queue rather than relying on a later serialization
        # failure in the listener.
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("IPC parameters must be JSON serializable") from exc
        if len(encoded) > MAX_IPC_MESSAGE_BYTES:
            raise ValueError("IPC parameters exceed the 1 MiB limit")
        return value

    @field_validator("client_version")
    @classmethod
    def client_version_is_printable(cls, value: str) -> str:
        if any(ord(char) < 0x20 for char in value):
            raise ValueError("client version contains control characters")
        return value

    @field_validator("request_id")
    @classmethod
    def request_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("request_id must be a UUIDv4")
        return value


class EmptyParams(StrictModel):
    """Parameter object for commands that intentionally accept no arguments."""

    pass


class IpcErrorResponse(StrictModel):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=1000)
    retryable: bool = False
    details: dict[str, Any] | None = None

    @field_validator("details")
    @classmethod
    def details_are_bounded_json(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if len(value) > 32:
            raise ValueError("IPC error details contain too many fields")
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("IPC error details must be JSON serializable") from exc
        if len(encoded) > 16 * 1024:
            raise ValueError("IPC error details exceed the 16 KiB limit")
        return value


class IpcResponse(StrictModel):
    protocol_version: int
    request_id: UUID
    ok: bool
    result: dict[str, Any] | None = None
    error: IpcErrorResponse | None = None

    @model_validator(mode="after")
    def validate_result(self) -> IpcResponse:
        if self.ok and self.error is not None:
            raise ValueError("successful IPC responses cannot contain errors")
        if self.ok and self.result is None:
            raise ValueError("successful IPC responses must contain a result")
        if not self.ok and self.error is None:
            raise ValueError("failed IPC responses must contain an error")
        return self

    @field_validator("request_id")
    @classmethod
    def response_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("request_id must be a UUIDv4")
        return value


class TorrentSettingsParams(StrictModel):
    download_limit: int = Field(default=0, ge=0)
    upload_limit: int = Field(default=0, ge=0)
    connections: int = Field(default=250, ge=1)
    listen_port: int | None = Field(default=None, ge=1, le=65535)
    metadata_timeout: float = Field(default=300.0, gt=0)
    no_dht: bool = False
    no_pex: bool = False
    no_lsd: bool = False
    debug: bool = False


class JobAddParams(StrictModel):
    submission_id: UUID
    source_type: Literal["torrent_file", "magnet"]
    source_value: str = Field(min_length=1, max_length=32768)
    output_path: str = Field(min_length=1, max_length=32768)
    settings: TorrentSettingsParams = Field(default_factory=TorrentSettingsParams)

    @field_validator("submission_id", mode="before")
    @classmethod
    def parse_submission_id(cls, value: UUID | str) -> UUID | str:
        if isinstance(value, str):
            return UUID(value)
        return value

    @field_validator("submission_id")
    @classmethod
    def submission_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("submission_id must be a UUIDv4")
        return value

    @model_validator(mode="after")
    def validate_source_bound(self) -> JobAddParams:
        for field_name, value in (
            ("source_value", self.source_value),
            ("output_path", self.output_path),
        ):
            if "\x00" in value or any(ord(char) < 0x20 for char in value):
                raise ValueError(f"{field_name} contains control characters")
            if len(value.encode("utf-8")) > 32 * 1024:
                raise ValueError(f"{field_name} exceeds the 32 KiB limit")
        if self.source_type == "magnet" and len(self.source_value.encode("utf-8")) > 16 * 1024:
            raise ValueError("magnet URI exceeds the 16 KiB limit")
        return self


class JobListParams(StrictModel):
    status: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=50, ge=1, le=1000)
    terminal_only: bool = False

    @field_validator("status")
    @classmethod
    def status_must_be_known(cls, value: str | None) -> str | None:
        if value is not None:
            from torrent_cli.models.job import JobStatus

            try:
                JobStatus(value.lower())
            except ValueError as exc:
                raise ValueError(f"unknown job status: {value}") from exc
        return value

    @model_validator(mode="after")
    def terminal_filter_is_consistent(self) -> JobListParams:
        if self.terminal_only and self.status is not None:
            from torrent_cli.models.job import JobStatus

            if JobStatus(self.status.lower()) not in {
                JobStatus.COMPLETED,
                JobStatus.FAILED,
                JobStatus.INTERRUPTED,
            }:
                raise ValueError("terminal_only requires a terminal job status")
        return self


class JobGetParams(StrictModel):
    identifier: str = Field(min_length=1, max_length=64)
    events: bool = False

    @field_validator("identifier")
    @classmethod
    def identifier_is_safe(cls, value: str) -> str:
        if any(ord(char) < 0x20 for char in value):
            raise ValueError("job identifier contains control characters")
        return value


class InspectStartParams(StrictModel):
    source_type: Literal["torrent_file", "magnet"]
    source_value: str = Field(min_length=1, max_length=32768)
    settings: TorrentSettingsParams = Field(default_factory=TorrentSettingsParams)

    @model_validator(mode="after")
    def validate_source_bound(self) -> InspectStartParams:
        if "\x00" in self.source_value or any(ord(char) < 0x20 for char in self.source_value):
            raise ValueError("source_value contains control characters")
        if len(self.source_value.encode("utf-8")) > 32 * 1024:
            raise ValueError("source_value exceeds the 32 KiB limit")
        if self.source_type == "magnet" and len(self.source_value.encode("utf-8")) > 16 * 1024:
            raise ValueError("magnet URI exceeds the 16 KiB limit")
        return self


class InspectOperationParams(StrictModel):
    inspection_id: UUID

    @field_validator("inspection_id", mode="before")
    @classmethod
    def parse_inspection_id(cls, value: UUID | str) -> UUID | str:
        if isinstance(value, str):
            return UUID(value)
        return value

    @field_validator("inspection_id")
    @classmethod
    def inspection_id_must_be_v4(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("inspection_id must be a UUIDv4")
        return value


class InfoHashesPayload(StrictModel):
    """Normalized optional v1/v2 hashes returned by metadata inspection."""

    v1: str | None = None
    v2: str | None = None

    @model_validator(mode="after")
    def require_an_identity(self) -> InfoHashesPayload:
        if not self.v1 and not self.v2:
            raise ValueError("metadata must include a v1 or v2 info hash")
        return self


class MetadataPayload(StrictModel):
    name: str = Field(min_length=1)
    total_size: int = Field(ge=0)
    file_count: int = Field(ge=0)
    piece_count: int = Field(ge=0)
    info_hashes: InfoHashesPayload
    tracker_count: int = Field(ge=0)


# Responses are validated separately from the transport envelope.  Keeping a
# typed allowlist here prevents a newly added daemon command from accidentally
# returning an arbitrary object over IPC while still allowing the job payload
# to evolve with the persistence schema.
class PingResult(StrictModel):
    status: Literal["ok"]
    state: Literal["starting", "running", "stopping"]
    instance_id: str
    daemon_version: str
    protocol_version: Literal[2]
    pid: int = Field(gt=0)
    capabilities: list[str]

    @field_validator("instance_id")
    @classmethod
    def instance_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("instance_id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("instance_id must be a UUIDv4")
        return value

    @field_validator("capabilities")
    @classmethod
    def capabilities_are_allowlisted(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)) or any(item not in IPC_CAPABILITIES for item in value):
            raise ValueError("daemon capabilities are invalid")
        return value


class DaemonStatusResult(StrictModel):
    state: Literal["starting", "running", "stopping"]
    pid: int = Field(gt=0)
    instance_id: str
    uptime_seconds: int = Field(ge=0)
    app_version: str
    protocol_version: Literal[2]
    active_count: int = Field(ge=0)
    max_active_downloads: int = Field(ge=1, le=32)
    download_rate_bps: int = Field(ge=0)
    upload_rate_bps: int = Field(ge=0)
    peer_count: int = Field(ge=0)
    seed_count: int = Field(ge=0)
    active_jobs: list[ActiveJobPayload] = Field(max_length=32)
    capabilities: list[str]
    database: HEALTH_STATES
    engine: HEALTH_STATES
    ipc: HEALTH_STATES
    main_loop: HEALTH_STATES

    @field_validator("instance_id")
    @classmethod
    def instance_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("instance_id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("instance_id must be a UUIDv4")
        return value

    @field_validator("capabilities")
    @classmethod
    def capabilities_are_allowlisted(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)) or any(item not in IPC_CAPABILITIES for item in value):
            raise ValueError("daemon capabilities are invalid")
        return value

    @model_validator(mode="after")
    def active_count_matches_rows(self) -> DaemonStatusResult:
        if self.active_count != len(self.active_jobs):
            raise ValueError("active_count does not match active_jobs")
        if self.active_count > self.max_active_downloads:
            raise ValueError("active_count exceeds daemon capacity")
        return self


class JobAddResult(StrictModel):
    job_id: str = Field(min_length=1)
    status: str = Field(min_length=1)
    accepted: Literal[True]

    @field_validator("job_id")
    @classmethod
    def job_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("job_id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("job_id must be a UUIDv4")
        return value

    @field_validator("status")
    @classmethod
    def status_is_known(cls, value: str) -> str:
        from torrent_cli.models.job import JobStatus

        try:
            JobStatus(value)
        except ValueError as exc:
            raise ValueError("unknown job status") from exc
        return value


class JobPayload(StrictModel):
    id: str = Field(min_length=1)
    name: str | None = None
    source_type: Literal["torrent_file", "magnet"]
    source_fingerprint: str = Field(min_length=1)
    output_path: str = Field(min_length=1)
    status: str = Field(min_length=1)
    progress: float | None = None
    wanted_done_bytes: int = Field(ge=0)
    wanted_total_bytes: int | None = Field(default=None, ge=0)
    download_rate_bps: int = Field(ge=0)
    upload_rate_bps: int = Field(ge=0)
    peer_count: int = Field(ge=0)
    seed_count: int = Field(ge=0)
    info_hash_v1: str | None = None
    info_hash_v2: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)
    started_at: str | None = None
    completed_at: str | None = None
    last_progress_at: str | None = None

    @field_validator("status")
    @classmethod
    def status_is_known(cls, value: str) -> str:
        from torrent_cli.models.job import JobStatus

        try:
            JobStatus(value)
        except ValueError as exc:
            raise ValueError("unknown job status") from exc
        return value

    @field_validator("error_code")
    @classmethod
    def error_code_is_known(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from torrent_cli.models.job import JobErrorCode

        try:
            JobErrorCode(value)
        except ValueError as exc:
            raise ValueError("unknown job error code") from exc
        return value

    @field_validator("id")
    @classmethod
    def id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("job id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("job id must be a UUIDv4")
        return value


class EventPayload(StrictModel):
    id: int = Field(ge=0)
    job_id: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    from_status: str | None = None
    to_status: str | None = None
    message: str | None = None
    details: dict[str, Any] | None = None
    created_at: str = Field(min_length=1)

    @field_validator("job_id")
    @classmethod
    def job_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("event job ID must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("event job ID must be a UUIDv4")
        return value

    @field_validator("event_type")
    @classmethod
    def event_type_is_known(cls, value: str) -> str:
        from torrent_cli.models.job import JobEventType

        try:
            JobEventType(value)
        except ValueError as exc:
            raise ValueError("unknown job event type") from exc
        return value

    @field_validator("from_status", "to_status")
    @classmethod
    def event_status_is_known(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from torrent_cli.models.job import JobStatus

        try:
            JobStatus(value)
        except ValueError as exc:
            raise ValueError("unknown event job status") from exc
        return value


class JobListResult(StrictModel):
    jobs: list[JobPayload]


class JobGetResult(StrictModel):
    job: JobPayload
    events: list[EventPayload] | None = None


class ActiveJobPayload(StrictModel):
    id: str = Field(min_length=1)
    name: str | None = None
    status: str = Field(min_length=1)
    progress: float | None = None
    wanted_done_bytes: int = Field(ge=0)
    wanted_total_bytes: int | None = Field(default=None, ge=0)
    download_rate_bps: int = Field(ge=0)
    upload_rate_bps: int = Field(ge=0)
    peer_count: int = Field(ge=0)
    seed_count: int = Field(ge=0)
    eta_seconds: int | None = Field(default=None, ge=0)

    @field_validator("id")
    @classmethod
    def id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("active job ID must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("active job ID must be a UUIDv4")
        return value

    @field_validator("status")
    @classmethod
    def active_status_is_known(cls, value: str) -> str:
        if value not in {
            "created",
            "validating",
            "metadata",
            "fetching_metadata",
            "checking",
            "downloading",
        }:
            raise ValueError("unknown active torrent state")
        return value


class AggregateSnapshotPayload(StrictModel):
    """The fixed aggregate portion of a dashboard snapshot.

    Keeping this as a model (rather than an unbounded ``dict[str, int]``)
    makes dashboard responses fail closed when a daemon accidentally emits a
    field from a future protocol or a non-numeric counter.
    """

    active_count: int = Field(ge=0)
    download_rate_bps: int = Field(ge=0)
    upload_rate_bps: int = Field(ge=0)
    peer_count: int = Field(ge=0)
    seed_count: int = Field(ge=0)


class DashboardSnapshotParams(StrictModel):
    completed: int = Field(default=5, ge=0, le=20)


class DashboardSnapshotResult(StrictModel):
    daemon_instance_id: str = Field(min_length=1)
    state: Literal["starting", "running", "stopping"]
    uptime_seconds: int = Field(ge=0)
    sampled_at: int = Field(ge=0)
    active_count: int = Field(ge=0)
    max_active_downloads: int = Field(ge=1, le=32)
    aggregate: AggregateSnapshotPayload
    active: list[ActiveJobPayload] = Field(max_length=32)
    recent_completed: list[JobPayload] = Field(max_length=20)
    database: HEALTH_STATES
    engine: HEALTH_STATES
    ipc: HEALTH_STATES
    main_loop: HEALTH_STATES

    @field_validator("daemon_instance_id")
    @classmethod
    def daemon_instance_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("daemon_instance_id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("daemon_instance_id must be a UUIDv4")
        return value

    @model_validator(mode="after")
    def active_count_matches_rows(self) -> DashboardSnapshotResult:
        if self.active_count != len(self.active):
            raise ValueError("active_count does not match active rows")
        if self.aggregate.active_count != self.active_count:
            raise ValueError("aggregate active_count does not match snapshot")
        if self.active_count > self.max_active_downloads:
            raise ValueError("active_count exceeds daemon capacity")
        return self


class InspectionResult(StrictModel):
    inspection_id: str = Field(min_length=1)
    state: Literal["pending", "complete", "failed"]
    metadata: MetadataPayload | None = None
    error: str | None = None

    @field_validator("inspection_id")
    @classmethod
    def inspection_id_is_v4(cls, value: str) -> str:
        try:
            identifier = UUID(value)
        except ValueError as exc:
            raise ValueError("inspection_id must be a UUIDv4") from exc
        if identifier.version != 4:
            raise ValueError("inspection_id must be a UUIDv4")
        return value


class InspectionCancelResult(StrictModel):
    cancelled: bool


class ShutdownResult(StrictModel):
    status: Literal["shutdown accepted"]
    active_job_ids: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("active_job_ids")
    @classmethod
    def active_job_ids_are_v4(cls, value: list[str]) -> list[str]:
        for item in value:
            try:
                identifier = UUID(item)
            except ValueError as exc:
                raise ValueError("active job IDs must be UUIDv4 values") from exc
            if identifier.version != 4:
                raise ValueError("active job IDs must be UUIDv4 values")
        return value


COMMAND_RESULT_MODELS: dict[str, type[StrictModel]] = {
    "system.ping": PingResult,
    "system.status": DaemonStatusResult,
    "system.shutdown": ShutdownResult,
    "job.add": JobAddResult,
    "job.list": JobListResult,
    "job.get": JobGetResult,
    "dashboard.snapshot": DashboardSnapshotResult,
    "metadata.inspect.start": InspectionResult,
    "metadata.inspect.get": InspectionResult,
    "metadata.inspect.cancel": InspectionCancelResult,
}


def validate_command_result(command: str, result: dict[str, Any]) -> dict[str, Any]:
    """Validate and return a command result without exposing model objects."""

    model = COMMAND_RESULT_MODELS.get(command)
    if model is None:
        raise ValueError("unknown IPC command")
    return model.model_validate(result).model_dump(mode="json")


COMMAND_PARAM_MODELS: dict[str, type[StrictModel]] = {
    "system.ping": EmptyParams,
    "system.status": EmptyParams,
    "system.shutdown": EmptyParams,
    "job.add": JobAddParams,
    "job.list": JobListParams,
    "job.get": JobGetParams,
    "dashboard.snapshot": DashboardSnapshotParams,
    "metadata.inspect.start": InspectStartParams,
    "metadata.inspect.get": InspectOperationParams,
    "metadata.inspect.cancel": InspectOperationParams,
}
