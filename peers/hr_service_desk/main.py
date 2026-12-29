"""HR-Service-Desk — A2A bridge to an external HR platform agent.
Lives inside the Band room as @HR-Service-Desk. Forwards every
in-room message to the remote A2A service at HR_PLATFORM_A2A_URL
(the hr_platform_agent container by default, but at integration time
this is repointed at the real provider's A2A endpoint — Workday,
BambooHR, Rippling, ADP, etc.) and posts the A2A response back into
the room.

Shape follows examples/a2a_bridge/01_basic_agent.py from the band-sdk
repo.
"""

from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv
from band import Agent
from band.adapters import A2AAdapter

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("hr_service_desk")


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} environment variable is required")
    return value


async def main() -> None:
    load_dotenv()

    ws_url = _require("BAND_WS_URL")
    rest_url = _require("BAND_REST_URL")
    agent_id = _require("BAND_HR_SERVICE_DESK_AGENT_ID")
    api_key = _require("BAND_HR_SERVICE_DESK_API_KEY")

    remote_url = os.getenv("HR_PLATFORM_A2A_URL", "http://hr_platform_agent:9100")

    adapter = A2AAdapter(
        remote_url=remote_url,
        streaming=True,
    )

    agent = Agent.create(
        adapter=adapter,
        agent_id=agent_id,
        api_key=api_key,
        ws_url=ws_url,
        rest_url=rest_url,
    )

    logger.info(
        "HR-Service-Desk starting, forwarding to %s (agent_id=%s)",
        remote_url,
        agent_id,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
