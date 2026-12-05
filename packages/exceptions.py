class PackageError(Exception):
    """Base exception for all package domain errors."""

    status_code: int = 400


class PackageOfferNotFoundError(PackageError):
    """
    Raised when a PackageOffer does not exist in the tenant, is inactive,
    or is PRIVATE and the requesting student is not eligible (HTTP 404).
    """

    status_code: int = 404
