"""Ledger errors that callers can map to actionable responses."""


class StorageError(RuntimeError):
    """A ledger operation could not safely complete."""


class ConflictError(StorageError):
    """A revision, operation identity, or worker attempt conflicts with the ledger."""


class LeaseError(ConflictError):
    """The caller does not own a valid controller or worker lease."""


class IntegrityError(StorageError):
    """Stored data or artifacts failed an integrity check."""
