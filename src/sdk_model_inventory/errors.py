"""Exceptions raised by sdk-model-inventory."""


class InventoryError(Exception):
    """Base class for all expected tool errors."""


class SourceError(InventoryError):
    """A source descriptor or source artifact could not be resolved."""


class ModelValidationError(SourceError):
    """A source model is malformed or internally inconsistent."""


class BaselineError(InventoryError):
    """A pinned S3 baseline model could not be loaded or validated."""


class DiffError(InventoryError):
    """A diff could not be computed from the supplied snapshots."""


class ProposalError(InventoryError):
    """An overlay proposal could not be produced safely."""


class OverlayError(InventoryError):
    """An existing overlay is malformed or unsafe to modify."""


class RecipeError(InventoryError):
    """A generation recipe/configuration is malformed or inconsistent."""
