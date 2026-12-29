"""habitica_set_rest and how the overview shows it."""

from __future__ import annotations

from typing import Any

from fastmcp import Client

from tests.fake_habitica import FakeHabitica
from tests.helpers import call


def toggles(fake: FakeHabitica) -> int:
    return sum(1 for r in fake.api_requests() if r.path.endswith("/user/sleep"))


async def test_rest_and_resume_show_in_the_overview(
    client: Client[Any], fake: FakeHabitica
) -> None:
    fake.user["stats"]["hp"] = 5
    before = await call(client, "habitica_get_overview")

    paused = await call(client, "habitica_set_rest", resting=True)
    during = await call(client, "habitica_get_overview")
    resumed = await call(client, "habitica_set_rest", resting=False)

    assert "resting" not in before
    assert "habitica_set_rest" in before["warnings"][0]
    assert (paused["status"], paused["resting"]) == ("done", True)
    assert during["resting"] is True
    assert "warnings" not in during  # low HP is no danger while resting
    assert (resumed["status"], resumed["resting"]) == ("done", False)
    assert fake.user["preferences"]["sleep"] is False


async def test_asking_for_the_current_state_never_toggles_it(
    client: Client[Any], fake: FakeHabitica
) -> None:
    await call(client, "habitica_get_overview")
    fake.user["preferences"]["sleep"] = True  # changed in the Habitica app meanwhile

    result = await call(client, "habitica_set_rest", resting=True)

    assert (result["status"], result["resting"]) == ("no_change", True)
    assert toggles(fake) == 0
