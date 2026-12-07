"""Read and validate settings from environment variables (.env).

A wrong value stops the server at start-up with a clear message, instead of
silently producing wrong bills later.
"""

import os
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ImproperlyConfigured

TRUE_VALUES = ("1", "true", "yes", "on")
FALSE_VALUES = ("0", "false", "no", "off", "")


def env_bool(name, default=False, environ=None):
    environ = os.environ if environ is None else environ
    raw = environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ImproperlyConfigured(f"{name} must be True or False, got {raw!r}.")


def env_list(name, default="", environ=None):
    environ = os.environ if environ is None else environ
    return [item.strip() for item in environ.get(name, default).split(",") if item.strip()]


def env_decimal(name, default, minimum=None, maximum=None, environ=None):
    """A money/rate value with 2 decimal places, checked against a range."""
    environ = os.environ if environ is None else environ
    raw = environ.get(name, default)
    try:
        value = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        raise ImproperlyConfigured(f"{name} must be a number, got {raw!r}.") from None
    if not value.is_finite():
        raise ImproperlyConfigured(f"{name} must be a number, got {raw!r}.")
    if minimum is not None and value < Decimal(minimum):
        raise ImproperlyConfigured(f"{name} must be at least {minimum}, got {raw!r}.")
    if maximum is not None and value > Decimal(maximum):
        raise ImproperlyConfigured(f"{name} must be at most {maximum}, got {raw!r}.")
    return value.quantize(Decimal("0.01"))


def env_int(name, default, minimum=None, maximum=None, environ=None):
    environ = os.environ if environ is None else environ
    raw = environ.get(name, default)
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be a whole number, got {raw!r}.") from None
    if minimum is not None and value < minimum:
        raise ImproperlyConfigured(f"{name} must be at least {minimum}, got {raw!r}.")
    if maximum is not None and value > maximum:
        raise ImproperlyConfigured(f"{name} must be at most {maximum}, got {raw!r}.")
    return value
