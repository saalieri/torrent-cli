from __future__ import annotations


class StorageError(Exception):
    """Base class for expected persistence failures."""


class DatabaseUnavailableError(StorageError):
    pass


class JobNotFoundError(StorageError):
    pass


class AmbiguousJobIdError(StorageError):
    pass


class InvalidStateTransitionError(StorageError):
    pass
