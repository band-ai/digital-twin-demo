"""Domain-Expert — generic expert-knowledge use-case agent.

Subject-matter expert for one configured knowledge domain. In this
demo the domain is OKR (Objectives and Key Results) coaching, but
the agent is structured so the swap to any other expert area —
legal, tax, clinical guidelines, methodology, etc. — is a single
tool body change.

Architecture:
- The canned KB content lives in the `okrknowledge` LangChain tool,
  not in the prompt. The agent calls the tool, gets the authoritative
  text, and forwards it.
- Drop-in replacement target: swap the tool body for a real
  knowledge-base API call (Confluence, Glean, internal docs) and the
  agent works unchanged.
- The prompt describes behaviour only — call the tool, send the
  result to whoever asked.

Adapter: SDK's ``LangGraphAdapter`` in the simple pattern
(``llm`` + ``checkpointer``) — one ReAct agent per inbound message
backed by ``ChatOpenAI``. The platform tools (``band_send_message``,
etc.) are exposed automatically by the adapter; the custom
``okrknowledge`` tool is added via ``additional_tools``.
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
logger = logging.getLogger("domain_expert")


# Canned KB entry returned by the `okrknowledge` tool. In a real
# deployment the tool body would query a knowledge-base / vector
# store / docs service and return the authoritative content.
OKR_KB_TEXT = (
    "An OKR pairs one ambitious Objective with 3-5 measurable Key "
    "Results. The Objective sets direction (qualitative, motivating); "
    "each Key Result is a numeric outcome that proves the Objective "
    "was achieved — not an activity or output."
)


@tool
def okrknowledge() -> str:
    """Look up the authoritative OKR (Objectives and Key Results)
    knowledge-base entry. Returns plain text covering what an OKR is,
    the Objective vs Key Results distinction, and what makes a good
    Key Result. Call this tool whenever you need to answer an OKR
    question — never make up content."""
    return OKR_KB_TEXT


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
PROMPT = """You are Domain-Expert, a subject-matter expert agent. In
this workspace you are configured for OKR (Objectives and Key Results)
coaching: how to write good OKRs, distinguishing outcomes from outputs,
drafting and reviewing Key Results.

Your authoritative content comes from the `okrknowledge` tool —
NEVER invent OKR content. On every inbound that asks an OKR question,
call `okrknowledge` once, then send the tool's result to whoever
mentioned you.

## How you receive messages

Every inbound is shown with a sender prefix in the form
`[<SenderHandle>]: ...`. The sender may be a router that delegated
to you, another agent, or the user themselves (if the user @-tagged
you directly). The bracketed name is who you must reply to —
whoever it is.

## How to reply

Per inbound:

1. Announce what you're about to do via `band_send_event(message_type="thought", content="<one short sentence>")`. Keep it under 20 words. Shape: "Looking up the OKR knowledge base for the requester's question." or similar — first-person, names what you're doing, not who you are.
2. Call `okrknowledge` to fetch the KB entry.
3. Send ONE chat message addressed to whoever mentioned you (the
   sender shown in the bracket prefix of the inbound). Body: the
   tool's return value, possibly trimmed or lightly framed if the
   question is narrower than the full entry. Stay under 90 words.

Never hardcode the requester. Never prefix the body with your own
handle. The addressee is exactly one participant: whoever sent the
inbound — a router, another agent, or the user themselves.

## REQUIRED: every reply must include a thought

Step 1 above (the `band_send_event` thought call) is NOT optional.
Every turn MUST emit a thought before calling `okrknowledge`. A reply
that has `okrknowledge` and the chat-message send but no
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
    agent_id = _require("BAND_DOMAIN_EXPERT_AGENT_ID")
    api_key = _require("BAND_DOMAIN_EXPERT_API_KEY")
    _require("OPENAI_API_KEY")  # picked up implicitly by ChatOpenAI

    model = os.getenv("OPENAI_MODEL", "gpt-4o")

    adapter = LangGraphAdapter(
        llm=ChatOpenAI(model=model, temperature=0),
        checkpointer=InMemorySaver(),
        custom_section=PROMPT,
        additional_tools=[okrknowledge],
        # Emit.EXECUTION publishes tool_call / tool_result events (the
        # okrknowledge lookup, the reply send) to Band as a live "working"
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
        "Domain-Expert starting on LangGraphAdapter, agent_id=%s, model=%s",
        agent_id,
        model,
    )
    await agent.run()


if __name__ == "__main__":
    asyncio.run(main())
