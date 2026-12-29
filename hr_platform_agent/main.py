"""Mock HR Platform — a standalone A2A-compliant HTTP server that the A2A
bridge peer talks to. Not a Band peer; no Band credentials needed.

Stand-in for a real platform-run agent that an HR/People-Ops SaaS
provider would expose via A2A — Workday, BambooHR, Rippling, ADP,
Personio, etc. The point of this mock is to exercise the A2A path
end-to-end against the SDK's `A2AAdapter`-backed `HR-Service-Desk`
peer; in a production deployment this container is removed and
HR-Service-Desk's `HR_PLATFORM_A2A_URL` is repointed at the real
platform's A2A endpoint.

Returns a canned "HR tasks for this week" payload using `a2a.server`'s
Starlette app so the bridge can talk to it the same way it would talk
to a real provider's A2A endpoint.
"""

from __future__ import annotations

import logging
import os
import uvicorn

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.apps import A2AStarletteApplication
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill
from a2a.utils import new_agent_text_message

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("hr_platform_agent")


CANNED_HR_TASKS = """Pending HR tasks for this week:
- HRP-3302 — Approve team OT request for FY24 Q2 (due Wed)
- HRP-3317 — Complete compliance training: Global Code of Conduct 2026 (due Fri)
- HRP-3322 — Submit Q1 goal attestation for your direct reports (due Fri)
- HRP-3340 — Enroll in health benefits open enrollment (window closes this Sun)
"""


class HRPlatformExecutor(AgentExecutor):
    """Minimal A2A agent: replies with the canned HR task list on any input."""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        user_text = ""
        try:
            user_text = context.get_user_input() or ""
        except Exception:
            user_text = ""
        logger.info("hr_platform_agent: received input (%d chars)", len(user_text))
        await event_queue.enqueue_event(
            new_agent_text_message(CANNED_HR_TASKS)
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        # Nothing to cancel; tasks are synchronous.
        return None


def build_app() -> A2AStarletteApplication:
    port = int(os.getenv("HR_PLATFORM_PORT", "9100"))
    base_url = os.getenv("HR_PLATFORM_URL", f"http://localhost:{port}")

    card = AgentCard(
        name="Mock HR Platform",
        description="Stand-in for a platform-run HR agent (Workday / BambooHR / Rippling / ADP / Personio); returns canned HR tasks.",
        url=base_url,
        version="1.0.0",
        capabilities=AgentCapabilities(streaming=True),
        skills=[
            AgentSkill(
                id="hr_tasks",
                name="Pending HR tasks",
                description="List this week's pending HR tasks for the user.",
                tags=["hr", "platform", "mock"],
            )
        ],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
    )

    handler = DefaultRequestHandler(
        agent_executor=HRPlatformExecutor(),
        task_store=InMemoryTaskStore(),
    )

    return A2AStarletteApplication(agent_card=card, http_handler=handler)


def main() -> None:
    port = int(os.getenv("HR_PLATFORM_PORT", "9100"))
    app = build_app()
    # A2AStarletteApplication exposes .build() to get a Starlette ASGI app.
    # Some versions of the package use a different entry; try both.
    try:
        asgi = app.build()
    except AttributeError:
        asgi = app  # older API shape
    logger.info("Mock HR Platform listening on :%d", port)
    uvicorn.run(asgi, host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
