"""habitica_get_adherence against the fake Habitica API (tasks seeded with history)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastmcp import Client

from tests.fake_habitica import FakeHabitica
from tests.helpers import call, call_error


def ms(iso: str) -> int:
    """Habitica stores history dates as JavaScript timestamps (milliseconds)."""
    return int(datetime.fromisoformat(iso).replace(tzinfo=UTC).timestamp() * 1000)


def done(day: int, hour: int = 23) -> dict[str, Any]:
    """Checked off on 2026-09-<day> (18:00 local by default, UTC-5)."""
    return {"date": ms(f"2026-09-{day:02d}T{hour}:00:00"), "value": 1.0, "isDue": True,
            "completed": True}  # fmt: skip


def not_done(day: int, *, due: bool = True) -> dict[str, Any]:
    """Written when Habitica started 2026-09-<day> (08:00 local): the last day it was open."""
    return {"date": ms(f"2026-09-{day:02d}T13:00:00"), "value": 0.0, "isDue": due,
            "completed": False}  # fmt: skip


def average(month: int) -> dict[str, Any]:
    """Habitica replaces old history with monthly averages."""
    return {"date": ms(f"2026-{month:02d}-01T14:00:00"), "value": 5.0}


OLD = {"createdAt": "2026-01-01T14:00:00Z", "startDate": "2026-01-01T14:00:00Z"}


def seed(fake: FakeHabitica) -> None:
    fake.add_tag("Salud")
    # Open every day from 09-09 to today (Wednesday 09-16).
    fake.add_task(
        type="daily", text="Meditar", tags=["Salud"], streak=1, **OLD,
        history=[
            average(7), done(9), done(10), not_done(12), done(12),
            not_done(14, due=False), done(14), not_done(16),
        ],
    )  # fmt: skip
    fake.add_task(
        type="daily", text="Leer", createdAt="2026-09-13T14:00:00Z",
        history=[not_done(14), done(14), not_done(16)],
    )  # fmt: skip
    fake.add_task(type="daily", text="Yoga", isDue=False)
    fake.add_task(
        type="habit", text="Beber agua", tags=["Salud"],
        history=[
            average(9),
            {"date": ms("2026-07-01T20:00:00"), "value": 9.0, "scoredUp": 5, "scoredDown": 0},
            {"date": ms("2026-09-15T20:00:00"), "value": 3.0, "scoredUp": 3, "scoredDown": 0},
            {"date": ms("2026-09-16T13:00:00"), "value": 2.0, "scoredUp": 1, "scoredDown": 2},
        ],
    )  # fmt: skip
    fake.add_task(type="habit", text="Ejercicio")
    fake.add_task(type="todo", text="Pagar luz")


async def test_adherence_reports_dailies_weakest_first_and_habits_by_use(
    client: Client[Any], fake: FakeHabitica
) -> None:
    seed(fake)

    report = await call(client, "habitica_get_adherence")

    assert (report["period_start"], report["period_end"]) == ("2026-08-17", "2026-09-16")
    assert report["days_recorded"] == 7  # 2026-09-09 .. 2026-09-15
    leer, meditar, yoga = report["dailies"]
    assert leer | {"id": ""} == {
        "id": "", "text": "Leer", "due_days": 3, "completed_days": 1, "rate": 0.33,
        "streak": 0, "recent": "-x-", "completed_today": False,
    }  # fmt: skip
    # Days before the monthly averages end are not blamed on the user.
    assert meditar | {"id": ""} == {
        "id": "", "text": "Meditar", "due_days": 6, "completed_days": 4, "rate": 0.67,
        "streak": 1, "recent": "xx-xx-", "completed_today": False,
    }  # fmt: skip
    assert yoga | {"id": ""} == {
        "id": "", "text": "Yoga", "due_days": 0, "completed_days": 0, "streak": 0
    }  # fmt: skip
    assert [(h["text"], h["up"], h["down"], h["active_days"]) for h in report["habits"]] == [
        ("Beber agua", 4, 2, 2),
        ("Ejercicio", 0, 0, 0),
    ]
    assert report["habits"][0]["last_scored"] == "2026-09-16"
    assert "last_scored" not in report["habits"][1]
    assert any("recorded only 7 of the last 30 days" in note for note in report["notes"])


async def test_days_without_opening_habitica_are_reported_apart(
    client: Client[Any], fake: FakeHabitica
) -> None:
    """Open on 09-07 and 09-08, then away until today."""
    weekdays = dict.fromkeys(("m", "t", "w", "th", "f"), True) | {"s": False, "su": False}
    created = {"createdAt": "2026-09-07T14:00:00Z", "startDate": "2026-09-07T14:00:00Z"}
    fake.add_task(type="daily", text="Marcada", **created, history=[done(7), done(8)])
    fake.add_task(
        type="daily", text="Laboral", **created, repeat=weekdays, history=[done(7), not_done(16)]
    )
    fake.add_task(type="daily", text="Cada 3", **created, frequency="daily", everyX=3,
                  history=[done(7)])  # fmt: skip
    fake.add_task(type="daily", text="Mensual", **created, frequency="monthly", daysOfMonth=[7],
                  history=[done(7)])  # fmt: skip

    report = await call(client, "habitica_get_adherence", days=10)

    rows = {d["text"]: d for d in report["dailies"]}
    # 09-09 .. 09-15: seven days, five of them weekdays.
    keys = ("due_days", "completed_days", "rate", "unrecorded_days", "strict_rate", "recent")
    assert [rows["Marcada"][k] for k in keys] == [2, 2, 1.0, 7, 0.22, "???????"]
    assert [rows["Laboral"][k] for k in keys] == [2, 1, 0.5, 5, 0.14, "x-?????"]
    assert [rows["Cada 3"][k] for k in keys] == [1, 1, 1.0, 2, 0.33, "x??"]  # 09-10, 09-13
    assert "strict_rate" not in rows["Mensual"]
    assert report["dailies"][0]["text"] == "Laboral"
    assert report["days_recorded"] == 2
    assert any("strict_rate" in note for note in report["notes"])


async def test_checks_made_before_the_day_started_count_for_the_day_before(
    client: Client[Any], fake: FakeHabitica
) -> None:
    created = {"createdAt": "2026-09-13T14:00:00Z", "startDate": "2026-09-13T14:00:00Z"}
    # Two checks on 09-15: 09-14 first, then its own day.
    fake.add_task(type="daily", text="Dos", **created,
                  history=[not_done(14), done(15, 12), done(15)])  # fmt: skip
    # Checked on 09-15 for 09-14; 09-15 itself was missed.
    fake.add_task(type="daily", text="Tarde", **created,
                  history=[not_done(14), done(15, 12), not_done(16)])  # fmt: skip
    # Checked this morning for yesterday; today's is still open.
    fake.add_task(type="daily", text="Hoy", **created,
                  history=[not_done(14), not_done(15), done(16, 12)])  # fmt: skip

    report = await call(client, "habitica_get_adherence", days=7)

    recent = {d["text"]: d["recent"] for d in report["dailies"]}
    assert recent == {"Dos": "-xx", "Tarde": "-x-", "Hoy": "--x"}


async def test_checking_a_daily_today_does_not_count_until_the_day_ends(
    client: Client[Any], fake: FakeHabitica
) -> None:
    fake.add_task(type="daily", text="Meditar")

    await call(client, "habitica_score_task", task="Meditar", direction="up")
    report = await call(client, "habitica_get_adherence")

    assert report["dailies"][0]["due_days"] == 0
    assert report["dailies"][0]["completed_today"] is True


async def test_adherence_filters_by_type_tag_and_period(
    client: Client[Any], fake: FakeHabitica
) -> None:
    seed(fake)

    habits_only = await call(client, "habitica_get_adherence", task_type="habit")
    tagged = await call(client, "habitica_get_adherence", tag="salud")
    week = await call(client, "habitica_get_adherence", days=7, task_type="daily")

    assert "dailies" not in habits_only
    assert habits_only["days_recorded"] == 0
    assert [d["text"] for d in tagged["dailies"]] == ["Meditar"]
    assert [h["text"] for h in tagged["habits"]] == ["Beber agua"]
    assert week["period_start"] == "2026-09-09"
    assert "notes" not in week  # 7 of 7 days recorded
    error = await call_error(client, "habitica_get_adherence", tag="Trabajo")
    assert "does not exist" in error
    assert "Salud" in error


async def test_adherence_costs_two_requests_and_refreshes_after_scoring(
    client: Client[Any], fake: FakeHabitica
) -> None:
    seed(fake)

    await call(client, "habitica_get_adherence")
    await call(client, "habitica_get_adherence", task_type="habit")
    first = len(fake.api_requests())
    await call(client, "habitica_score_task", task="Ejercicio", direction="up")
    report = await call(client, "habitica_get_adherence", task_type="habit")

    assert first == 2  # the second report is served from the cache
    history_reads = [
        r
        for r in fake.api_requests()
        if r.path.endswith("/tasks/user") and r.query.get("history") != "false"
    ]
    assert len(history_reads) == 2  # scoring invalidated the cached history
    assert ("Ejercicio", 1) in [(h["text"], h["up"]) for h in report["habits"]]


async def test_no_habit_scored_note(client: Client[Any], fake: FakeHabitica) -> None:
    fake.add_task(type="habit", text="Ejercicio")

    report = await call(client, "habitica_get_adherence")

    assert report["notes"] == ["No habit was scored in this period."]
    assert report["days_recorded"] == 0
