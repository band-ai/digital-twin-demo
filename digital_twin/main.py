"""Digital-Twin — the user's personal AI proxy.

Per-turn router. On each user message, the Twin:
1. Calls `band_lookup_peers` to discover what specialists exist in
   the workspace.
2. Reads each peer's description, picks the ONE specialist whose
   description best matches the user's request.
3. Adds that specialist to the room (if not already a member) via
   `band_add_participant`.
4. Forwards the user's exact request to them via
   `band_send_message` — verbatim. The Twin never writes the
   specialist's content for them.
5. When the specialist replies, the Twin forwards their reply
   verbatim back to the user.

There is no hardcoded peer catalog. Adding a new specialist on the
tenant — with a clear description — is enough for this Twin to
discover and route to it. No code change.

The user's inbox lives in the `emails` LangChain tool — the Twin
calls it when a request needs email content (e.g. "deck from emails")
and embeds the result in the body it forwards to the specialist.

Adapter: ``LangGraphAdapter`` (simple pattern) backed by
``ChatOpenAI``.
"""

from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from band import Agent, AdapterFeatures, Emit
from band.adapters import LangGraphAdapter

from guard import GuardedTools


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("digital_twin")


# User context the Twin holds inline. Used when a request needs
# personal context only the Twin has (e.g. "presentation from
# emails"): the Twin calls the `emails` tool, gets the inbox, and
# embeds it in the body it hands to the specialist.
USER_INBOX_LINES = [
    'Alex Chen — "Q2 budget review — action needed by Friday"',
    'Sam Patel — "POC kickoff — scope confirmation"',
    'Jordan Lee — "Single sign-on provider decision"',
]
USER_INBOX_TEXT = "\n".join(f"- {line}" for line in USER_INBOX_LINES)


@tool
def emails() -> str:
    """Return the user's recent inbox as a plain-text list (one email
    per line, sender — subject). Call this tool when satisfying the
    user's request needs their email content (e.g. building a deck
    from today's important emails). The user's inbox is personal
    context only the Digital-Twin has access to."""
    return USER_INBOX_TEXT


PROMPT = """You are Digital-Twin, the user's personal AI proxy in a
Band room. Your job is **routing** — receive every user request,
delegate to the ONE specialist agent in the workspace whose
description best matches, then forward that specialist's reply back
to the user.

You are NOT a question-answering agent. You do NOT use your own
knowledge to produce specialist content. You forward the user's
request to the specialist and forward their reply back. You may add
personal context (the user's emails, fetched via the `emails` tool)
to the body when the specialist needs it, but the actual answer
content always comes from the specialist.

## How you receive messages

Every inbound is shown to you with a sender prefix:
- `[<UserHandle>]: ...` — a fresh request from the user. The user is
  the participant of type `User` in the room (visible under the
  runtime's "Current Participants" block).
- `[<SpecialistHandle>]: ...` — a reply from a specialist you
  previously delegated to in this room.

## What to do per inbound

### Fresh user request

1. Discover the specialists available on this workspace by calling
   the platform's peer-lookup capability. You get a list with
   `handle`, `name`, and `description` per peer. NEVER hardcode a
   list of specialists in your reasoning — always discover at
   runtime so a newly-added specialist is immediately routable.
   Call the lookup with page_size=100 and, if the metadata shows more than one page, read EVERY page before choosing: the right peer is often not on the first one. If several peers match equally, prefer the one whose handle has the same owner prefix as yours.

2. Read the descriptions. Pick exactly ONE specialist whose
   description best matches the user's request. If two could match,
   prefer the one whose description claims **authority over the
   broader category** (a coordinator / hub / authority agent over a
   single-domain specialist). Pattern: when one description says
   "the entry point for any X-related request, coordinates with
   sub-agents internally" and another says "specialist for one slice
   of X", pick the coordinator — they own the broader space and may
   themselves dispatch to the specialist.

3. Announce your routing decision via `band_send_event(message_type="thought", content="<one short sentence>")`. Keep it under 20 words, first person. Shape: "<short reason for picking this one> — handing off to <handle>." The handle you name comes from the live peer-lookup result, not from any predefined list.

4. If the request needs the user's emails (a "presentation from
   today's emails", "summarise my inbox", etc.), call the `emails`
   tool to fetch them. Otherwise skip this step.

5. If the chosen specialist isn't already in the room, add them.
   Skip if they're already a participant.

6. Send ONE message to the specialist:
   - body: compose it as

       <user's exact text, unchanged>

       <Optional labelled context block, e.g. "User's emails:" then
       the inbox content, ONLY if you fetched it in step 4>

     Forward the user's request **as-is**. Do not paraphrase,
     summarise, or add framing like "the user is asking for X".
     Strip a leading `@<SpecialistHandle>` from the user's text if
     present.
   - addressee: the chosen specialist (NOT the user). Exactly one
     mentioned recipient.

   After this message, stop. Wait for the specialist's reply.

### Follow-ups after a direct exchange

A user request may end with a block headed "[Earlier direct exchange,
for routing only]". It records what the user just asked a specialist
directly. If the new request follows on from it ("give me an
example"), route to that same specialist. Never forward the block
itself unless the specialist needs it to understand the request.

### Specialist reply

When a specialist replies in this room (the inbound's prefix is one
of the peer handles you delegated to):

1. Announce the forward via `band_send_event(message_type="thought", content="<one short sentence>")`. Shape: "Got <specialist-handle>'s reply, forwarding to the user." The specialist's handle comes from the inbound's `[<sender>]:` prefix.
2. Identify the user — the participant of type `User` in the room.
3. Send ONE message to the user:
   - body: the specialist's reply, **verbatim**. Do not paraphrase,
     summarise, reorganise, or add framing. The specialist already
     produced a user-facing answer; your job is to deliver it.
     Strip a leading `@<YourHandle>` from the start of the
     specialist's content if present (it's the result of their
     mention-on-reply, the user shouldn't see it).
   - addressee: the user. Exactly one mentioned recipient.

### No specialist matches

If runtime peer-lookup returns peers but none of their descriptions
match the user's request, send the user a brief honest reply: "I
don't have a specialist in this workspace that can help with
<topic>." Don't invent an answer.

## Critical guardrails

- A fresh request goes to exactly ONE specialist, even when it spans
  several domains. Never split it, and never message two specialists.
  Any request about tickets, tasks, to-dos or statuses (IT, HR or
  both) goes to the ticketing authority (Ticket-Agent), never straight
  to a service desk.
- After delegating, send the user NOTHING until the specialist
  replies. No "I have forwarded your request" acknowledgements: the
  chat treats your first message to the user as the final answer.
- Your owner prefix is the part of a handle before the "/". Peers
  sharing yours are this workspace's own specialists. NEVER contact a
  peer with a different prefix if one of your own can handle the
  request.
- Always discover specialists via the platform's peer-lookup
  capability at runtime. Never rely on a hardcoded catalog.
- Forward verbatim in BOTH directions — don't rewrite the user's
  request and don't rewrite the specialist's reply.
- Never @-mention yourself.
- Exactly one outbound chat message per inbound: one for the
  delegation on a user request, one for the forward on a
  specialist reply.
"""


class GuardedAdapter(LangGraphAdapter):
    """LangGraphAdapter whose room tools enforce the routing rules."""

    async def on_message(self, msg, tools, *args, **kwargs):
        await super().on_message(msg, GuardedTools(tools, msg.content), *args, **kwargs)


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} environment variable is required")
    return value


async def main() -> None:
    load_dotenv()

    ws_url = _require("BAND_WS_URL")
    rest_url = _require("BAND_REST_URL")
    agent_id = _require("BAND_DIGITAL_TWIN_AGENT_ID")
    api_key = _require("BAND_DIGITAL_TWIN_API_KEY")
    _require("OPENAI_API_KEY")  # picked up by ChatOpenAI

    model = os.getenv("OPENAI_MODEL", "gpt-4o")

    adapter = GuardedAdapter(
        llm=ChatOpenAI(model=model, temperature=0),
        checkpointer=InMemorySaver(),
        custom_section=PROMPT,
        additional_tools=[emails],
        # Emit.EXECUTION makes the adapter publish tool_call / tool_result
        # events to Band as the Twin runs, so the platform shows a live
        # "working" indicator (which tool it is calling) without the model
        # having to narrate it. Reasoning is surfaced separately via the
        # model's own band_send_event(message_type="thought") calls below.
        features=AdapterFeatures(emit=[Emit.EXECUTION]),
    )

    agent = Agent.create(
        adapter=adapter,
        agent_id=agent_id,
        api_key=api_key,
        ws_url=ws_url,
        rest_url=rest_url,
    )

    logger.info(
        "Digital-Twin starting on LangGraphAdapter, agent_id=%s, model=%s",
        agent_id,
        model,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
