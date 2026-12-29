"""``habitica_get_adherence``: how consistently the user really does their dailies and habits."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Annotated, Literal

from fastmcp import Context, FastMCP
from habiticalib import EntryHistory, Frequency, TaskData, TaskType
from pydantic import Field

from ..const import ADHERENCE_LIST_CAP, ADHERENCE_RECENT_DAYS
from ..dates import UserClock
from ..errors import ToolInputError
from ..gateway import HabiticaGateway
from ..models import AdherenceReport, DailyAdherence, HabitAdherence
from ..projections import REPEAT_KEY_BY_WEEKDAY
from ..resolve import find_tag
from ._common import READ_ONLY, READ_TAG, gateway_for, unknown_tag_message

ONE_DAY = timedelta(days=1)
REPEAT_KEYS = tuple(REPEAT_KEY_BY_WEEKDAY.values())  # Monday first, like date.weekday()
RECENT_MARK = {True: "x", False: "-", None: "?"}


def _dated(history: Sequence[EntryHistory]) -> list[EntryHistory]:
    return sorted((h for h in history if h.date is not None), key=lambda h: h.date)  # type: ignore[arg-type,return-value]


def _stamp(entry: EntryHistory, clock: UserClock) -> date:
    return clock.habitica_day(entry.date)  # type: ignore[arg-type]


def active_days(tasks: Sequence[TaskData], clock: UserClock) -> list[date]:
    """Days the user opened Habitica, as far as their tasks show it."""
    days = {_stamp(entry, clock) for task in tasks for entry in _dated(task.history)}
    days |= {clock.habitica_day(task.createdAt) for task in tasks if task.createdAt}
    return sorted(days)


def recorded_outcomes(
    task: TaskData, clock: UserClock, active: Sequence[date]
) -> dict[date, bool | None]:
    """What Habitica recorded per day: done, missed (``False``) or not due (``None``).

    Habitica writes the entries at different moments (``ops/scoreTask.js``, ``libs/cron.js``):

    - done: when the daily is checked off, so it belongs to that day, or to the day before if
      Habitica had not started the new day yet.
    - not done: when the next day starts, however much later the user returns. It then describes
      the last day Habitica was open; the days in between leave no entry at all.

    Entries without ``completed`` are the monthly averages Habitica keeps of old history.
    """
    outcomes: dict[date, bool | None] = {}
    for entry in _dated(task.history):
        stamp = _stamp(entry, clock)
        if entry.completed is None:
            continue
        if entry.completed:
            if outcomes.get(stamp):  # two checks in one day: the first was for the day before
                outcomes[stamp - ONE_DAY] = True
            outcomes[stamp] = True
            continue
        position = bisect_left(active, stamp)
        day = active[position - 1] if position else stamp - ONE_DAY
        if outcomes.get(day):
            if day == stamp - ONE_DAY:  # done and missed: the check was for the day before
                outcomes.setdefault(day - ONE_DAY, True)
            day = stamp - ONE_DAY
        outcomes[day] = None if entry.isDue is False else False
    today = clock.today()
    if outcomes.get(today) and not task.completed:  # checked today, before the day started
        del outcomes[today]
        outcomes[today - ONE_DAY] = True
    return outcomes


def was_scheduled(task: TaskData, day: date, clock: UserClock) -> bool | None:
    """Whether the current schedule makes the daily due on ``day``; ``None`` if not computed."""
    every = task.everyX or 1
    start = clock.local_date(task.startDate) if task.startDate else None
    if start is not None and day < start:
        return False
    if task.frequency is Frequency.DAILY and (start is not None or every == 1):
        return start is None or (day - start).days % every == 0
    if task.frequency is Frequency.WEEKLY and every == 1:
        return bool(getattr(task.repeat, REPEAT_KEYS[day.weekday()]))
    return None


def daily_adherence(
    task: TaskData, clock: UserClock, start: date, active: Sequence[date]
) -> tuple[DailyAdherence, set[date]]:
    """Adherence of one daily before today, plus the days Habitica recorded for it."""
    today = clock.today()
    outcomes = {
        day: done
        for day, done in recorded_outcomes(task, clock, active).items()
        if start <= day < today
    }
    due: dict[date, bool | None] = {d: done for d, done in outcomes.items() if done is not None}
    due_days, completed = len(due), sum(1 for done in due.values() if done)

    # Unrecorded days: from when the daily existed and its day-by-day history begins.
    first = max(start, clock.habitica_day(task.createdAt)) if task.createdAt else start
    if any(entry.completed is None for entry in task.history):
        first = max(first, min(outcomes, default=today))
    for offset in range((today - first).days):
        day = first + timedelta(days=offset)
        if day not in outcomes and was_scheduled(task, day, clock):
            due[day] = None
    unrecorded = len(due) - due_days
    recent = [due[day] for day in sorted(due)][-ADHERENCE_RECENT_DAYS:]
    return (
        DailyAdherence(
            id=str(task.id),
            text=task.text or "",
            due_days=due_days,
            completed_days=completed,
            rate=round(completed / due_days, 2) if due_days else None,
            unrecorded_days=unrecorded or None,
            strict_rate=round(completed / len(due), 2) if unrecorded else None,
            streak=task.streak or 0,
            recent="".join(RECENT_MARK[done] for done in recent) or None,
            completed_today=bool(task.completed) if task.isDue else None,
        ),
        set(outcomes),
    )


def habit_adherence(task: TaskData, clock: UserClock, start: date) -> HabitAdherence:
    """Habitica keeps one history entry per day with ``scoredUp``/``scoredDown`` counts.

    Entries without counts are the monthly averages Habitica keeps of old history.
    """
    up = down = 0
    days: set[date] = set()
    for entry in _dated(task.history):
        day = _stamp(entry, clock)
        ups, downs = entry.scoredUp or 0, entry.scoredDown or 0
        if day < start or not ups + downs:
            continue
        up += ups
        down += downs
        days.add(day)
    return HabitAdherence(
        id=str(task.id),
        text=task.text or "",
        up=up,
        down=down,
        active_days=len(days),
        last_scored=max(days) if days else None,
    )


async def build_adherence(
    gateway: HabiticaGateway,
    *,
    days: int = 30,
    task_type: Literal["daily", "habit"] | None = None,
    tag: str | None = None,
) -> AdherenceReport:
    """Two API calls at most: the tasks with history, and the user's clock and tags."""
    tasks = await gateway.get_tasks_with_history()
    clock, tags = await gateway.get_context()
    active = active_days(tasks, clock)
    if tag:
        found = find_tag(tags, tag)
        if found is None:
            raise ToolInputError(unknown_tag_message(tag, tags))
        tasks = [t for t in tasks if found.id in t.tags]
    today = clock.today()
    start = today - timedelta(days=days)

    dailies: list[DailyAdherence] = []
    recorded: set[date] = set()
    if task_type in (None, "daily"):
        for task in (t for t in tasks if t.Type is TaskType.DAILY):
            report, seen = daily_adherence(task, clock, start, active)
            dailies.append(report)
            recorded |= seen
    habits: list[HabitAdherence] = []
    if task_type in (None, "habit"):
        habits = [habit_adherence(t, clock, start) for t in tasks if t.Type is TaskType.HABIT]

    def weakest_first(daily: DailyAdherence) -> tuple[bool, float, int]:
        rate = daily.rate if daily.strict_rate is None else daily.strict_rate
        return rate is None, rate or 0.0, -daily.due_days

    dailies.sort(key=weakest_first)
    habits.sort(key=lambda h: (-(h.up + h.down), h.text))
    notes: list[str] = []
    if dailies and len(recorded) < days / 2:
        notes.append(
            f"Habitica recorded only {len(recorded)} of the last {days} days: days when the user "
            "did not open it leave no trace. 'rate' ignores them; 'strict_rate' counts them as "
            "missed, as Habitica does for damage. Use strict_rate if the user says they did "
            "nothing on those days; if unknown, ask."
        )
    if habits and not any(h.up + h.down for h in habits):
        notes.append("No habit was scored in this period.")
    if len(dailies) > ADHERENCE_LIST_CAP or len(habits) > ADHERENCE_LIST_CAP:
        notes.append(f"Lists were cut to {ADHERENCE_LIST_CAP}; filter by task_type or tag.")
    return AdherenceReport(
        period_start=start,
        period_end=today,
        days_recorded=len(recorded),
        dailies=dailies[:ADHERENCE_LIST_CAP],
        habits=habits[:ADHERENCE_LIST_CAP],
        notes=notes,
    )


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="habitica_get_adherence",
        title="Habitica: adherence report",
        annotations=READ_ONLY,
        tags={READ_TAG},
    )
    async def habitica_get_adherence(
        ctx: Context,
        days: Annotated[int, Field(ge=7, le=90, description="Period length in days")] = 30,
        task_type: Annotated[
            Literal["daily", "habit"] | None, Field(description="Only dailies or only habits")
        ] = None,
        tag: Annotated[str | None, Field(max_length=100, description="Tag name or id")] = None,
    ) -> AdherenceReport:
        """How consistently the user really did their dailies (completion rate over due days,
        streak, recent pattern) and habits (+/- counts, active days) in the last N days.
        Use it for weekly reviews or to decide which tasks to simplify, drop or reinforce."""
        gateway = await gateway_for(ctx)
        return await build_adherence(gateway, days=days, task_type=task_type, tag=tag)
