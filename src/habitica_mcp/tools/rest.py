"""``habitica_set_rest``: pause the damage of missed dailies (Habitica's Inn)."""

from __future__ import annotations

from typing import Annotated

from fastmcp import Context, FastMCP
from pydantic import Field

from ..gateway import HabiticaGateway
from ..models import RestResult
from ._common import IDEMPOTENT_UPDATE, WRITE_TAG, gateway_for

RESTING = (
    "Resting in the Inn: missed dailies cause no damage and keep their streaks. "
    "They are still recorded as missed. Turn it off when the user resumes the routine."
)
NOT_RESTING = "Not resting: missed dailies cause damage and reset streaks again."


async def set_rest(gateway: HabiticaGateway, resting: bool) -> RestResult:
    if await gateway.is_resting() == resting:
        status = "no_change"
    else:
        status = "done"
        resting = await gateway.toggle_rest()
    return RestResult(status=status, message=RESTING if resting else NOT_RESTING, resting=resting)


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="habitica_set_rest",
        title="Habitica: pause or resume (Inn)",
        annotations=IDEMPOTENT_UPDATE,
        tags={WRITE_TAG},
    )
    async def habitica_set_rest(
        ctx: Context,
        resting: Annotated[bool, Field(description="true = pause, false = resume")],
    ) -> RestResult:
        """Pause or resume the damage from missed dailies by resting in Habitica's Inn. For
        travel, illness, holidays or other unstable periods. Tasks and schedules do not change.
        Use it only when the user asks or agrees."""
        return await set_rest(await gateway_for(ctx), resting)
