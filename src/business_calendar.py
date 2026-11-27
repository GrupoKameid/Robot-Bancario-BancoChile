"""Calendario de días bancarios para Chile.

Los feriados se obtienen del paquete `holidays`, ya declarado en requirements.txt.
Este módulo no consulta servicios externos ni mantiene estado persistente.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from typing import Iterator


class BusinessCalendarError(RuntimeError):
    """No fue posible determinar el calendario bancario chileno."""


@lru_cache(maxsize=32)
def _holidays_for_years(years: tuple[int, ...]):
    try:
        import holidays
    except ImportError as exc:
        raise BusinessCalendarError(
            "El paquete 'holidays' no está instalado. Ejecuta "
            "python -m pip install -r requirements.txt."
        ) from exc

    try:
        return holidays.Chile(years=list(years))
    except Exception as exc:
        raise BusinessCalendarError(
            f"No se pudo cargar el calendario de feriados de Chile: {exc}"
        ) from exc


def chile_holidays_between(start: date, end: date):
    """Devuelve el conjunto de feriados que cubre el intervalo inclusivo."""
    first_year = min(start.year, end.year) - 1
    last_year = max(start.year, end.year) + 1
    return _holidays_for_years(tuple(range(first_year, last_year + 1)))


def is_chile_business_day(day: date) -> bool:
    """True si la fecha es lunes-viernes y no es feriado chileno."""
    if day.weekday() >= 5:
        return False
    holidays = chile_holidays_between(day, day)
    return day not in holidays


def previous_chile_business_day(day: date) -> date:
    """Devuelve el día bancario anterior a `day` (no incluye el propio día)."""
    candidate = day - timedelta(days=1)
    holidays = chile_holidays_between(candidate, day)
    while candidate.weekday() >= 5 or candidate in holidays:
        candidate -= timedelta(days=1)
    return candidate


def iter_chile_business_days(start: date, end: date) -> Iterator[date]:
    """Itera días bancarios en el intervalo inclusivo [start, end]."""
    if end < start:
        return
    holidays = chile_holidays_between(start, end)
    current = start
    while current <= end:
        if current.weekday() < 5 and current not in holidays:
            yield current
        current += timedelta(days=1)
