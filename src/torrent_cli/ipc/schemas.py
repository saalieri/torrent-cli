from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IPC_PROTOCOL_VERSION = 1
MAX_IPC_MESSAGE_BYTES = 1_048_576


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
    listen_port: int = Field(default=6881, ge=1, le=65535)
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


# Responses are validated separately from the transport envelope.  Keeping a
# typed allowlist here prevents a newly added daemon command from accidentally
# returning an arbitrary object over IPC while still allowing the job payload
# to evolve with the persistence schema.
class PingResult(StrictModel):
    status: Literal["ok"]
    state: str
    instance_id: str
    daemon_version: str
    protocol_version: int
    pid: int = Field(gt=0)


class DaemonStatusResult(StrictModel):
    state: str
    pid: int = Field(gt=0)
    instance_id: str
    uptime_seconds: int = Field(ge=0)
    app_version: str
    protocol_version: int
    active_job_id: str | None = None
    torrent_state: str | None = None
    database: str
    engine: str
    ipc: str
    main_loop: str


class JobAddResult(StrictModel):
    job_id: str = Field(min_length=1)
    status: str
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


class InspectionResult(StrictModel):
    inspection_id: str = Field(min_length=1)
    state: Literal["pending", "complete", "failed"]
    metadata: dict[str, Any] | None = None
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


COMMAND_RESULT_MODELS: dict[str, type[StrictModel]] = {
    "system.ping": PingResult,
    "system.status": DaemonStatusResult,
    "system.shutdown": ShutdownResult,
    "job.add": JobAddResult,
    "job.list": JobListResult,
    "job.get": JobGetResult,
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
    "metadata.inspect.start": InspectStartParams,
    "metadata.inspect.get": InspectOperationParams,
    "metadata.inspect.cancel": InspectOperationParams,
}
