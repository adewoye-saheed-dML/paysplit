"""Money helpers. All money is integer minor units (kobo for NGN). Never floats."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY = "NGN"
MINOR_PER_MAJOR = 100
BPS_DENOMINATOR = 10_000  # 100% == 10_000 basis points


def percent_of(amount_minor: int, bps: int) -> int:
    """Return `bps` basis points of `amount_minor`, FLOORED to the minor unit.

    Flooring guarantees rounding can never over-allocate: the sum of allocations is
    always <= the base amount. Any sub-kobo fraction stays in the salary account.
    """
    if not isinstance(amount_minor, int) or not isinstance(bps, int):
        raise TypeError("amount_minor and bps must be int")
    if amount_minor < 0:
        raise ValueError("amount_minor must be >= 0")
    if not 0 < bps <= BPS_DENOMINATOR:
        raise ValueError("bps must be in 1..10000")
    return (amount_minor * bps) // BPS_DENOMINATOR


def major_to_minor(value: str | int | Decimal) -> int:
    """Convert a major-unit string such as "1500.50" to minor units (150050)."""
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"invalid amount: {value!r}") from exc
    return int((dec * MINOR_PER_MAJOR).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_minor(amount_minor: int, currency: str = CURRENCY) -> str:
    """Human formatting, e.g. 6000000 -> '₦60,000.00'. Display only."""
    symbol = {"NGN": "₦"}.get(currency, currency + " ")
    sign = "-" if amount_minor < 0 else ""
    major, minor = divmod(abs(amount_minor), MINOR_PER_MAJOR)
    return f"{sign}{symbol}{major:,}.{minor:02d}"
