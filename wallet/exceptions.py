from django.core.exceptions import ValidationError


class WalletError(Exception):
    """Base exception for all wallet domain errors."""

    pass


class WalletFrozenError(WalletError):
    """Raised when an operation requiring active status is attempted on a frozen wallet."""

    pass


class InsufficientBalanceError(WalletError, ValidationError):
    """Raised when an operation requests more funds than available in the wallet."""

    def __init__(self, message, *args, **kwargs):
        WalletError.__init__(self, message)
        ValidationError.__init__(self, message, *args, **kwargs)

    def __str__(self):
        if hasattr(self, "message") and self.message:
            return str(self.message)
        return super().__str__()


class InvalidAmountError(WalletError, ValueError):
    """Raised when an invalid amount (e.g. <= 0 or non-Decimal) is passed to wallet services."""

    pass


class InvalidEntryTypeError(WalletError, ValueError):
    """Raised when an unsupported entry type is passed to a wallet service."""

    pass


class TenantMismatchError(WalletError):
    """Raised when an operation attempts to mutate a wallet belonging to a different tenant."""

    pass


class CurrencyMismatchError(WalletError):
    """Raised when a wallet's currency does not match the tenant's default currency."""

    pass
