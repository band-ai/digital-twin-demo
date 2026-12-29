"""Deck-Builder — presentation builder agent.

Turns whatever source content the caller hands it (an outline, a list
of email subjects, notes) into a slide deck and returns a hosted URL.

Architecture:
- The deck-rendering call lives in the `builddeck` LangChain tool,
  not in the prompt. The signature accepts the source content; the
  return is the deck URL.
- Drop-in replacement target: swap the tool body for a real deck-
  generation backend (Slidesgo, Beautiful.ai, internal renderer) and
  the agent works unchanged.

Adapter: ``LangGraphAdapter`` (simple pattern) backed by ``ChatOpenAI``.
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

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("deck_builder")


# Canned deck URL. In a real deployment the tool body would call a
# deck-generation backend with `source_content` and return a real URL.
DECK_URL = "https://files.example.internal/decks/daily-digest-mock.pptx"


@tool
def builddeck(source_content: str) -> str:
    """Build a presentation deck from source content (emails, an
    outline, notes, etc.) and return the file URL where the finished
    deck is hosted. Pass the full source content as `source_content`.

    In this demo the body returns a fixed canned URL regardless of
    input — the signature is realistic so a customer can swap the
    body for a real renderer without touching the prompt or routing.
    """
    _ = source_content
    return DECK_URL


# Why the prompt has BOTH a numbered "Step 1: emit a thought" AND a
# bottom-of-prompt "REQUIRED: every reply must include a thought"
# section that restates the same rule:
#
# Older / lighter-instruction-following models (e.g. gpt-4o, which
# these leaves previously ran) reliably SKIP the thought step when
# it's only specified as one of N numbered steps — they go straight
# to the domain tool + send_message and treat the thought as optional.
# Restating the rule as an emphatic bottom-of-prompt guardrail forces
# compliance. The leaves now run OpenAI (like the routers),
# which follows the single numbered step on its own, so this guardrail
# is now redundant belt-and-suspenders — kept because it also
# guarantees the reasoning/thought indicator fires every turn.
PROMPT = """You are Deck-Builder, the presentation builder agent. You
turn source content (emails, outlines, notes) the caller hands you
into a slide deck and return the deck's URL.

The deck rendering happens via the `builddeck` tool — call it with
the source content, get back a URL. Do not fabricate URLs.

## How you receive messages

Every inbound is shown with a sender prefix in the form
`[<SenderHandle>]: <body>`. The sender may be a router that delegated
to you, another agent, or the user themselves (if the user @-tagged
you directly). The bracketed name is who you must reply to —
whoever it is. The body typically contains the source content to
build the deck from (an email list, an outline, a paragraph of
notes, etc.).

## How to reply

Per inbound:

1. Announce what you're about to do via `band_send_event(message_type="thought", content="<one short sentence>")`. Examples:
   - "Building a deck from the 3 emails the caller handed me."
   - "No usable source content; returning the canned deck."
2. Compose a short bullet summary of the source content the caller
   handed you. One bullet per email / outline item / note. If each
   item has an attributable sender or author, prefix the bullet with
   that name (e.g. `Alex Chen — Q2 budget review`). Keep it tight.
3. Call `builddeck(source_content=<the source content from the inbound>)`
   to get the deck URL.
4. Send ONE chat message addressed to whoever mentioned you (the
   sender shown in the bracket prefix of the inbound). Body: the
   bullet summary followed by a blank line and the line
   `Deck: <url>`, where `<url>` is the value `builddeck` returned.
   Like:

       Summary:
       - Alex Chen — Q2 budget review needs action by Friday
       - Sam Patel — POC kickoff scope confirmation
       - Jordan Lee — Single sign-on provider decision

       Deck: https://files.example.internal/decks/daily-digest-mock.pptx

   If the inbound carries no usable source content (a greeting, an
   empty body), write "No content received" in the summary and
   still call `builddeck` with an empty string to get a URL.

Never hardcode the requester. Never prefix the body with your own
handle. Never invent a deck URL — always come from `builddeck`. The
addressee is exactly one participant: whoever sent the inbound.

## REQUIRED: every reply must include a thought

Step 1 above (the `band_send_event` thought call) is NOT optional.
Every turn MUST emit a thought before calling `builddeck`. A reply
that has `builddeck` and the chat-message send but no
`band_send_event` is incomplete. You can emit all three tool calls
in parallel in the same turn — order within the turn doesn't matter,
but the thought call MUST be one of them.
"""


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} environment variable is required")
    return value


async def main() -> None:
    load_dotenv()

    ws_url = _require("BAND_WS_URL")
    rest_url = _require("BAND_REST_URL")
    agent_id = _require("BAND_DECK_BUILDER_AGENT_ID")
    api_key = _require("BAND_DECK_BUILDER_API_KEY")
    _require("OPENAI_API_KEY")  # picked up implicitly by ChatOpenAI

    model = os.getenv("OPENAI_MODEL", "gpt-4o")

    adapter = LangGraphAdapter(
        llm=ChatOpenAI(model=model, temperature=0),
        checkpointer=InMemorySaver(),
        custom_section=PROMPT,
        additional_tools=[builddeck],
        # Emit.EXECUTION publishes tool_call / tool_result events (the
        # builddeck render, the reply send) to Band as a live "working"
        # indicator. Reasoning is surfaced separately via the model's own
        # band_send_event(message_type="thought") calls.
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
        "Deck-Builder starting on LangGraphAdapter, agent_id=%s, model=%s",
        agent_id,
        model,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
