"""Horario de la sucursal: apertura, rangos y textos de horario."""

import logging
from datetime import date, datetime, timedelta
from typing import Any, List, Optional
from services.branch_hours import (
    branch_local_now,
    get_temporary_status,
    override_day_ranges,
    parse_time_to_minutes,
    temporary_status_applies_on,
)

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderScheduleMixin:
    """Horario de la sucursal: apertura, rangos y textos de horario."""

    @staticmethod
    def _parse_time_to_minutes(time_value: Any) -> Optional[int]:
        return parse_time_to_minutes(time_value)

    @staticmethod
    def _python_weekday_to_schedule_day(python_weekday: int) -> int:
        """Convert Python weekday (Mon=0..Sun=6) to schedule day (Dom=0..Sab=6)."""
        return (python_weekday + 1) % 7

    @classmethod
    def _get_day_sched(cls, schedule: Any, schedule_day: int) -> Any:
        """Return the DaySchedule (model or dict) for a given schedule day, or None."""
        days = schedule.days if hasattr(schedule, "days") else schedule.get("days", [])
        for d in days:
            day_num = d.day if hasattr(d, "day") else d.get("day")
            if day_num == schedule_day:
                return d
        return None

    @classmethod
    def _day_sched_hours(cls, day_sched: Any) -> List[tuple[int, int]]:
        """Extract list of (start_min, end_min) tuples from a DaySchedule."""
        hours = (
            day_sched.hours if hasattr(day_sched, "hours") else day_sched.get("hours", [])
        )
        result: List[tuple[int, int]] = []
        for tr in hours:
            open_str = tr.open if hasattr(tr, "open") else tr.get("open", "")
            close_str = tr.close if hasattr(tr, "close") else tr.get("close", "")
            start = cls._parse_time_to_minutes(open_str)
            end = cls._parse_time_to_minutes(close_str)
            if start is not None and end is not None:
                result.append((start, end))
        return result

    @classmethod
    def _weekly_day_ranges(cls, schedule: Any, local_date: date) -> List[tuple[int, int]]:
        """Rangos del horario semanal para el día de la semana de `local_date`."""
        day_sched = cls._get_day_sched(
            schedule, cls._python_weekday_to_schedule_day(local_date.weekday())
        )
        if not day_sched:
            return []
        is_open = (
            day_sched.isOpen if hasattr(day_sched, "isOpen") else day_sched.get("isOpen", True)
        )
        if not is_open:
            return []
        return cls._day_sched_hours(day_sched)

    @staticmethod
    def _override_ranges_for_date(
        schedule: Any, local_date: date, include_undated: bool
    ) -> Optional[List[tuple[int, int]]]:
        """Rangos impuestos por el override diario si aplica en `local_date`, o None.

        Ver services/branch_hours.py para las reglas (fecha en hora de Cuba,
        openTime/closeTime, overrides legacy sin fecha).
        """
        ts = get_temporary_status(schedule)
        if not temporary_status_applies_on(ts, local_date, include_undated=include_undated):
            return None
        return override_day_ranges(ts)

    @classmethod
    def _effective_day_ranges(
        cls, schedule: Any, local_date: date, include_undated: bool = True
    ) -> List[tuple[int, int]]:
        """Rangos de apertura reales de un día: el override si aplica, si no el semanal."""
        override = cls._override_ranges_for_date(schedule, local_date, include_undated)
        if override is not None:
            return override
        return cls._weekly_day_ranges(schedule, local_date)

    @staticmethod
    def _format_ranges(ranges: List[tuple[int, int]]) -> str:
        return ", ".join(
            f"{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d}" for s, e in ranges
        )

    @classmethod
    def _format_schedule_for_day(
        cls,
        schedule: Any,
        target_python_weekday: int,
        local_date: Optional[date] = None,
        include_undated: bool = True,
    ) -> str:
        """Horario de un día para mensajes de error.

        Si se pasa `local_date` y ese día tiene override diario, se muestra el
        horario especial en vez del semanal.
        """
        if not schedule:
            return "no configurado"

        if local_date is not None:
            override = cls._override_ranges_for_date(schedule, local_date, include_undated)
            if override is not None:
                if not override:
                    return "cerrado (horario especial del día)"
                return f"{cls._format_ranges(override)} (horario especial del día)"

        target_day = cls._python_weekday_to_schedule_day(target_python_weekday)
        day_sched = cls._get_day_sched(schedule, target_day)
        if not day_sched:
            return "cerrado"

        is_open = (
            day_sched.isOpen if hasattr(day_sched, "isOpen") else day_sched.get("isOpen", True)
        )
        if not is_open:
            return "cerrado"

        ranges = cls._day_sched_hours(day_sched)
        if not ranges:
            return "cerrado"

        return cls._format_ranges(ranges)

    @staticmethod
    def _get_branch_local_now() -> datetime:
        return branch_local_now()

    @classmethod
    def _is_branch_open_now(cls, schedule: Any, now_local: datetime) -> bool:
        """¿Está abierta la sucursal en `now_local` (hora de Cuba)?

        El override diario (temporaryStatus) solo cuenta si su fecha es la de
        hoy; los legacy sin fecha siguen aplicando indefinidamente. "Cerrado
        hoy" cierra el día entero, incluida la cola de un turno nocturno de
        ayer. Un override de ayer con horario especial que cruza la medianoche
        cuenta para la madrugada de hoy, igual que los rangos nocturnos del
        horario semanal.
        """
        if not schedule:
            return True

        current_minutes = now_local.hour * 60 + now_local.minute
        today = now_local.date()
        yesterday = today - timedelta(days=1)

        today_ranges = cls._effective_day_ranges(schedule, today)
        if cls._override_ranges_for_date(schedule, today, include_undated=True) == []:
            return False

        for start, end in today_ranges:
            if start == 0 and end == 24 * 60:
                return True
            if start < end and start <= current_minutes < end:
                return True
            if start > end and current_minutes >= start:  # overnight start
                return True

        # Overnight ranges inherited from yesterday (e.g. 22:00-02:00)
        for start, end in cls._effective_day_ranges(schedule, yesterday):
            if start > end and current_minutes < end:
                return True

        return False

    @classmethod
    def _is_branch_open_at(cls, schedule: Any, target_local: datetime) -> bool:
        """Check if branch is open at a specific future datetime.

        Aplica el override diario solo si tiene fecha y es la de `target_local`
        (p. ej. "cerrado hoy" rechaza un pedido programado para hoy, pero no uno
        para mañana). Los overrides legacy sin fecha se ignoran aquí, como antes.
        """
        if not schedule:
            return True

        target_minutes = target_local.hour * 60 + target_local.minute
        ranges = cls._effective_day_ranges(
            schedule, target_local.date(), include_undated=False
        )

        for start, end in ranges:
            if start == 0 and end == 24 * 60:
                return True
            if start < end and start <= target_minutes < end:
                return True
            if start > end and (target_minutes >= start or target_minutes < end):  # overnight
                return True

        return False

    @staticmethod
    def _coerce_bool(value: Any) -> Optional[bool]:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            val = value.strip().lower()
            if val in {"true", "1", "yes"}:
                return True
            if val in {"false", "0", "no"}:
                return False
        return None

    def _is_branch_open_for_pickup(self, schedule: Any) -> bool:
        """Validate pickup availability using branch local time and shared schedule parser."""
        if not schedule:
            return True

        now_local = self._get_branch_local_now()
        return self._is_branch_open_now(schedule, now_local)
