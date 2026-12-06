class PackageError(Exception):
    """Base exception for all package domain errors."""

    status_code: int = 400


class PackageOfferNotFoundError(PackageError):
    """
    Raised when a PackageOffer does not exist in the tenant, is inactive,
    or is PRIVATE and the requesting student is not eligible (HTTP 404).
    """

    status_code: int = 404


class StudentPackageNotFoundError(PackageError):
    """Raised when a requested StudentPackage does not exist for the student/tenant (HTTP 404)."""

    status_code: int = 404


class InsufficientPackageCreditsError(PackageError):
    """Raised when a StudentPackage has no open credits remaining for booking."""

    status_code: int = 400


class PackageExpiredError(PackageError):
    """Raised when attempting to book with an expired StudentPackage."""

    status_code: int = 400


class PackageBookingHorizonError(PackageError):
    """Raised when a booking start_at exceeds the package booking horizon or grace deadline."""

    status_code: int = 400


class ZeroRefundCancellationError(PackageError):
    """Raised when a mid-package cancellation would yield a $0.00 refund."""

    status_code: int = 400


class PackageCancellationError(PackageError):
    """Raised when a StudentPackage cannot be cancelled due to status, expiry, or open bookings."""

    status_code: int = 400
