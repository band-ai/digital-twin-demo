"""Routing rules enforced in code, because a prompt alone can be ignored.

- One chat message per turn, so the Twin cannot fan a request out itself.
- The service desks are reached through Ticket-Agent only. The exception
  is a follow-up to a desk the user has just tagged directly.
"""

import os

DESKS = {
    "it-service-desk": "BAND_IT_SERVICE_DESK_AGENT_ID",
    "hr-service-desk": "BAND_HR_SERVICE_DESK_AGENT_ID",
}


def _slug(value: str) -> str:
    return value.lstrip("@").split("/")[-1].lower()


class GuardedTools:
    """Wraps the SDK's room tools for a single turn."""

    def __init__(self, tools, inbound: str):
        self._tools = tools
        self._sent = False
        tagged = inbound.lower()
        self._blocked: set[str] = set()
        for slug, env in DESKS.items():
            if f"user asked {slug}:" not in tagged:
                self._blocked |= {slug, os.getenv(env, slug)}

    def __getattr__(self, name):
        return getattr(self._tools, name)

    def _is_blocked(self, identifier) -> bool:
        if isinstance(identifier, dict):
            identifier = identifier.get("id") or identifier.get("handle") or ""
        return identifier in self._blocked or _slug(identifier) in self._blocked

    async def execute_tool_call(self, tool_name, arguments):
        refusal = "Not allowed: hand ticket and task requests to Ticket-Agent."
        if tool_name == "band_add_participant":
            if self._is_blocked(arguments.get("identifier", "")):
                return refusal
        if tool_name == "band_send_message":
            if any(self._is_blocked(m) for m in arguments.get("mentions") or []):
                return refusal
            if self._sent:
                return "Not allowed: you already sent your one message this turn. Stop."
            # Claimed before awaiting: tool calls can run in parallel.
            self._sent = True
            try:
                result = await self._tools.execute_tool_call(tool_name, arguments)
            except BaseException:
                self._sent = False
                raise
            # The SDK reports some failures as a string instead of raising.
            if isinstance(result, str):
                self._sent = False
            return result

        result = await self._tools.execute_tool_call(tool_name, arguments)
        if tool_name == "band_lookup_peers" and isinstance(result, dict):
            result["data"] = [
                p for p in result.get("data") or []
                if not (self._is_blocked(p.get("id") or "") or self._is_blocked(p.get("handle") or ""))
            ]
        return result
