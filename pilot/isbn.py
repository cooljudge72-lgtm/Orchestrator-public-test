"""Strict ISBN-13 check (task T-006). Standard library only, synthetic data only."""

_ASCII_DIGITS = frozenset("0123456789")
_ALLOWED = _ASCII_DIGITS | {"-"}
_PREFIXES = ("978", "979")


def is_valid_isbn13(value):
    """Return True only for a valid ISBN-13 string, otherwise False.

    Raises TypeError when ``value`` is not a ``str``. For any ``str`` it returns
    exactly True or False and never raises.

    A valid value contains only ASCII digits and hyphens, does not start or end
    with a hyphen, has no two consecutive hyphens, has exactly 13 digits once
    the hyphens are removed, starts with 978 or 979, and has a weighted digit
    sum (weights 1, 3, 1, 3, ... from the first digit) divisible by 10.
    """
    if not isinstance(value, str):
        raise TypeError("is_valid_isbn13 expects a str, got " + type(value).__name__)
    # ASCII only: str.isdigit() would also accept Arabic-Indic or full-width digits.
    if not value or not set(value) <= _ALLOWED:
        return False
    if value[0] == "-" or value[-1] == "-" or "--" in value:
        return False
    digits = value.replace("-", "")
    if len(digits) != 13 or not digits.startswith(_PREFIXES):
        return False
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(digits))
    return total % 10 == 0
