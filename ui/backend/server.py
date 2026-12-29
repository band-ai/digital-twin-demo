"""ui-backend — talks Band directly as the human user.

  Browser  →  POST /chat {text, contextId}  →  ui-backend
                                                  ├─ create user-owned room (first turn)
                                                  ├─ add @Digital-Twin to it
                                                  ├─ post user message mentioning @Digital-Twin
                                                  ├─ open WebSocket as the user (agent_id=None)
                                                  │  to subscribe to room messages
                                                  └─ stream SSE back to browser:
                                                       - `room` (once)
                                                       - `message` (one per in-room message)
                                                       - `done` (when Twin's synthesis lands)

This service replaces the old Node `server.js` proxy + the old Python
`bridge/` HTTP entry point. The browser's chat UI doesn't change.

Auth model: this is the demo's "user side". It uses a single dev user
API key (BAND_USER_API_KEY) — same key the provisioning script
uses. A real deployment would mint per-user keys from a session
cookie; the mock login page is a placeholder for that step.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from band.client.rest import (
    AsyncRestClient,
    ChatMessageRequest,
    ChatMessageRequestMentionsItem,
    ParticipantRequest,
)
from band.client.streaming import WebSocketClient
from band_rest import CreateMyChatRoomRequestChat


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("ui_backend")


# Inline @-mention pattern in user-typed text. Used to detect direct
# addressing like "@Domain-Expert what is an OKR?" so the message can
# bypass the Twin and go straight to that peer.
HANDLE_RE = re.compile(r"@([A-Za-z][A-Za-z0-9._-]*)")
# The platform canonicalizes inline mentions as `@[[<participant_id>]]`.
MENTION_TOKEN_RE = re.compile(r"@\[\[([0-9a-fA-F-]{36})\]\]")


def _require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} environment variable is required")
    return value


# ----- Per-session state ---------------------------------------------------


@dataclass
class Session:
    """One UI session = one Band room."""

    context_id: str
    room_id: str
    twin_agent_id: str
    # The human user's participant id in this room. Captured at room
    # creation. The Twin must mention this id on its synthesis (Band
    # rejects messages without a mention) and ui-backend filters
    # incoming WS messages to those that mention this id.
    user_participant_id: str | None = None
    waiting: asyncio.Queue = field(default_factory=asyncio.Queue)
    ws_task: asyncio.Task | None = None
    # participant_id -> display name, refreshed on demand to render @[[uuid]]
    participants: dict[str, str] = field(default_factory=dict)
    # message ids the user posted via /chat. Used to suppress echoes
    # in the user-side WS subscription (the browser already shows
    # what the user typed).
    pending_direct: tuple[str, str] | None = None
    last_direct: tuple[str, str, str] | None = None
    self_message_ids: set[str] = field(default_factory=set)
    # Message ids that have already been forwarded to the SSE stream.
    # The platform fires both `message_created` and `message_updated`
    # for the same id (created when the message-row is first inserted,
    # updated when an agent finalises content); without dedupe we'd
    # double-render every reply.
    forwarded_message_ids: set[str] = field(default_factory=set)


SESSIONS: dict[str, Session] = {}
ROOM_TO_CTX: dict[str, str] = {}


# ----- Helpers -------------------------------------------------------------


async def _find_peer_by_handle(rest: AsyncRestClient, handle: str) -> dict | None:
    """Look up an agent peer by handle in the human user's visible peer list.

    Paginates through the full peer list — tenants can have well over one
    page (100) of registered peers, and the target handle is not guaranteed
    to be on page 1.
    """
    own_ids = {v for k, v in os.environ.items() if k.startswith("BAND_") and k.endswith("_AGENT_ID")}
    fallback = None
    page = 1
    while True:
        try:
            resp = await rest.human_api_peers.list_my_peers(page=page, page_size=100)
        except AttributeError:
            # Older SDKs may expose this under a different group; try the
            # agent surface as a fallback. The user is also a "peer" listing
            # client.
            try:
                resp = await rest.agent_api_peers.list_agent_peers(page=page, page_size=100)
            except Exception as exc:  # pragma: no cover
                logger.warning("peer lookup failed: %s", exc)
                return None
        except Exception as exc:
            logger.warning("list_my_peers failed: %s", exc)
            return None
        data = resp.data or []
        if not data:
            return fallback
        for peer in data:
            ph = (getattr(peer, "handle", "") or "").lstrip("@")
            if ph.lower() == handle.lower() or ph.endswith(f"/{handle.lower()}"):
                match = {"id": peer.id, "handle": ph, "name": peer.name}
                # A shared workspace can hold several agents with this name:
                # prefer the one this install provisioned.
                if str(peer.id) in own_ids:
                    return match
                fallback = fallback or match
        page += 1


async def _render_mentions(content: str, participants: dict[str, str]) -> str:
    """Replace `@[[<uuid>]]` tokens with `@<display-name>`."""
    if "@[[" not in content:
        return content
    return MENTION_TOKEN_RE.sub(
        lambda m: f"@{participants.get(m.group(1), m.group(1))}",
        content,
    )


def _strip_leading_user_mention(content: str, user_id: str | None) -> str:
    """Strip a leading `@[[<user-id>]]` from the body before showing it
    in the chat UI.

    Band requires every message to have a body mention, so the
    Twin's synthesis is posted as `@[[<user-id>]] <answer>` to be
    accepted by the platform. But the chat UI is a 1-on-1 surface —
    the user shouldn't see their own @-tag on every reply. We strip
    here, leaving Band's wire format untouched.
    """
    if not user_id or not content:
        return content
    stripped = content.lstrip()
    user_token = f"@[[{user_id}]]"
    if stripped.startswith(user_token):
        return stripped[len(user_token):].lstrip()
    return content


# ----- Backend (long-lived, holds REST client + Twin lookup) --------------


class UIBackend:
    def __init__(self, rest: AsyncRestClient):
        self.rest = rest
        self._twin_peer: dict | None = None

    async def ensure_twin(self) -> dict:
        if self._twin_peer is None:
            handle = os.getenv("DIGITAL_TWIN_HANDLE", "Digital-Twin")
            peer = await _find_peer_by_handle(self.rest, handle)
            if not peer:
                raise RuntimeError(
                    f"Twin orchestrator with handle '{handle}' not found in tenant. "
                    "Run scripts/provision_agents.sh first."
                )
            self._twin_peer = peer
            logger.info(
                "Resolved Twin orchestrator: %s (%s)", peer["handle"], peer["id"]
            )
        return self._twin_peer

    async def ensure_session(self, context_id: str) -> Session:
        session = SESSIONS.get(context_id)
        if session:
            return session

        # Create a chat room owned by the human user. The user is the
        # only participant at this point — agents (the Twin or a
        # directly-mentioned peer) are added per-turn by
        # post_user_turn() based on the user's text.
        chat_resp = await self.rest.human_api_chats.create_my_chat_room(
            chat=CreateMyChatRoomRequestChat()
        )
        room_id = chat_resp.data.id

        session = Session(
            context_id=context_id, room_id=room_id, twin_agent_id=""
        )
        SESSIONS[context_id] = session
        ROOM_TO_CTX[room_id] = context_id

        # Capture the human user's participant id. The user is auto-
        # added when they create the room and is currently the only
        # participant.
        try:
            await _refresh_participants(session, rest=self.rest)
            if session.participants:
                session.user_participant_id = next(iter(session.participants))
        except Exception as exc:
            logger.warning(
                "Failed to capture user participant id (ctx=%s): %s",
                context_id,
                exc,
            )

        if not session.user_participant_id:
            logger.error(
                "Could not identify the user participant in room %s. The "
                "Twin's synthesis won't be able to mention the user; "
                "end-of-turn detection falls back to heuristic.",
                room_id,
            )

        # Open the user-side WebSocket subscription for this room.
        session.ws_task = asyncio.create_task(_subscribe_room(session))

        logger.info(
            "ensure_session: new user-owned room %s for ctx=%s "
            "(no agents pre-staged; per-turn routing in post_user_turn)",
            room_id,
            context_id,
        )
        return session

    async def post_user_turn(self, session: Session, text: str) -> None:
        """Post the user's turn into the room with per-turn routing.

        Routes:
        - If the user's text contains `@Handle` and that handle resolves
          to a known peer (other than the Twin), the message is addressed
          to that peer directly — the Twin doesn't process this turn.
          The user-typed `@<Handle>` is replaced in-place with the
          platform-canonical `@[[<peer-id>]]` token, so the body has
          exactly one mention (the canonical one) where the user put
          it — no duplicate `@<Handle>` literal floating around.
        - Otherwise the message goes to the Twin, who picks a specialist
          via band_lookup_peers and delegates. The `@[[<twin-id>]]`
          token is prefixed to the user's text (Band rejects mention-
          less messages).
        """
        target, mentioned_handle = await self._resolve_turn_target(text)
        await self._ensure_room_participant(session, target["id"])

        if mentioned_handle:
            # User explicitly @-tagged the target. Replace the typed
            # mention with the canonical platform token in-place so
            # the body reads naturally without a duplicated handle.
            body = re.sub(
                r"@" + re.escape(mentioned_handle) + r"\b",
                f"@[[{target['id']}]]",
                text,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            # No @-tag (or the tag was the Twin's): default routing
            # to the Twin. Prefix the canonical mention.
            body = f"@[[{target['id']}]] {text}"
            # The Twin does not see turns the user sent straight to a
            # specialist, so hand it the last one for follow-ups.
            if session.last_direct:
                name, question, answer = session.last_direct
                body += (
                    f"\n\n[Earlier direct exchange, for routing only]\n"
                    f"User asked {name}: {question}\n{name} answered: {answer}"
                )

        session.pending_direct = (target["name"], text) if mentioned_handle else None
        if not mentioned_handle:
            session.last_direct = None

        mention = ChatMessageRequestMentionsItem(
            id=target["id"], handle=target["handle"]
        )
        resp = await self.rest.human_api_messages.send_my_chat_message(
            chat_id=session.room_id,
            message=ChatMessageRequest(content=body, mentions=[mention]),
        )
        msg_id = getattr(getattr(resp, "data", None), "id", None)
        if msg_id:
            session.self_message_ids.add(str(msg_id))

    async def _resolve_turn_target(self, text: str) -> tuple[dict, str | None]:
        """Pick the agent who should handle this user turn.

        Returns ``(target_peer_dict, mentioned_handle_or_None)``:
        - If the user @-tagged a known non-Twin peer, returns that peer
          and the *exact handle string the user typed* (so the caller
          can replace it in-place with the platform-canonical mention).
        - Otherwise returns the Twin and ``None``.
        """
        twin = await self.ensure_twin()
        twin_handle = twin["handle"].split("/")[-1].lower()
        for handle in HANDLE_RE.findall(text):
            if handle.lower() == twin_handle:
                continue
            peer = await _find_peer_by_handle(self.rest, handle)
            if peer:
                logger.info(
                    "routing direct to @%s (user @-mention)", peer["handle"]
                )
                return peer, handle
        return twin, None

    async def _ensure_room_participant(
        self, session: Session, participant_id: str
    ) -> None:
        """Add a participant to the room if not already a member."""
        if str(participant_id) in session.participants:
            return
        try:
            await self.rest.human_api_participants.add_my_chat_participant(
                chat_id=session.room_id,
                participant=ParticipantRequest(
                    participant_id=participant_id, role="member"
                ),
            )
        except Exception as exc:
            # already-member is fine — log and continue
            logger.debug(
                "add participant %s to %s: %s",
                participant_id, session.room_id, exc,
            )
        # Refresh local cache so subsequent turns see the new participant
        try:
            await _refresh_participants(session, rest=self.rest)
        except Exception:
            pass


# Populated by main()
backend: UIBackend | None = None


# ----- WebSocket subscription for one room --------------------------------


async def _subscribe_room(session: Session) -> None:
    """Subscribe to room events as the human user. Forward each in-room
    message to session.waiting so /chat's SSE stream can flush it."""
    ws_url = os.environ["BAND_WS_URL"]
    api_key = os.environ["BAND_USER_API_KEY"]

    client = WebSocketClient(
        ws_url=ws_url,
        api_key=api_key,
        agent_id=None,
    )

    async def on_message_event(msg) -> None:
        # Skip the user's own posted message — the browser already
        # rendered it locally on submit, so echoing it would duplicate.
        msg_id = getattr(msg, "id", None)
        if msg_id and str(msg_id) in session.self_message_ids:
            return

        # Dedupe across (message_created + message_updated) firing for
        # the same id. Skip empty-content versions so we wait for the
        # final state (agent reply text fills in on update).
        content = getattr(msg, "content", None) or ""
        if not content.strip():
            return
        if msg_id and str(msg_id) in session.forwarded_message_ids:
            return
        if msg_id:
            session.forwarded_message_ids.add(str(msg_id))

        # Filter to messages mentioning the user. Inter-agent chatter
        # (Twin → use-case agent delegation, agent → Twin reply) stays
        # off the chat surface — the user only sees what's addressed
        # to them.
        if not _msg_mentions_user(msg, session):
            return

        # Hide the user's own @-tag from the chat surface — it's only
        # there because Band requires a body mention.
        content = _strip_leading_user_mention(content, session.user_participant_id)

        if "@[[" in content:
            need = {m.group(1) for m in MENTION_TOKEN_RE.finditer(content)}
            if any(p not in session.participants for p in need):
                with contextlib.suppress(Exception):
                    await _refresh_participants(session)

        rendered = await _render_mentions(content, session.participants)

        ts = getattr(msg, "inserted_at", None) or getattr(msg, "created_at", None)
        payload = {
            "from": getattr(msg, "sender_name", None) or "unknown",
            "content": rendered,
            "ts": ts.isoformat() if hasattr(ts, "isoformat") else ts,
        }
        if session.pending_direct:
            session.last_direct = (*session.pending_direct, rendered)
            session.pending_direct = None
        await session.waiting.put(("message", payload))

        # End-of-turn: any message that reaches this point is already
        # filtered to "mentions the user", which means an agent
        # addressed the user directly. That's the final message of
        # the turn regardless of which agent it came from:
        # - Twin-routed turn: the Twin forwards the specialist's reply
        #   to the user (specialist→Twin replies don't mention the
        #   user, so they're filtered out earlier).
        # - Direct user→specialist turn (user @-tagged a specialist):
        #   the specialist replies straight to the user. No Twin
        #   synthesis hop, but this IS the final reply.
        await session.waiting.put(("done", {}))

    # The SDK's join_chat_room_channel only registers `message_created`,
    # but the platform also fires `message_updated` when an agent
    # finalises content. Subscribe directly to the underlying channel
    # so we catch both events with the same handler.
    from band.client.streaming.client import MessageCreatedPayload

    async def phx_message_handler(phx_msg) -> None:
        if phx_msg.event not in ("message_created", "message_updated"):
            return
        try:
            validated = MessageCreatedPayload(**phx_msg.payload)
        except Exception as exc:
            logger.debug(
                "Failed to validate %s payload (room=%s): %s",
                phx_msg.event,
                session.room_id,
                exc,
            )
            return
        await on_message_event(validated)

    try:
        async with client:
            topic = f"chat_room:{session.room_id}"
            await client.client.subscribe_to_topic(topic, phx_message_handler)
            logger.info(
                "WS subscribed to room %s (ctx=%s) — listening for "
                "message_created + message_updated",
                session.room_id,
                session.context_id,
            )
            await client.run_forever()
    except asyncio.CancelledError:
        logger.info("WS subscription cancelled (ctx=%s)", session.context_id)
        raise
    except Exception:
        logger.exception("WS subscription error (ctx=%s)", session.context_id)


async def _refresh_participants(
    session: Session,
    rest: AsyncRestClient | None = None,
) -> None:
    """Refresh the participant id → display-name cache for a session.

    Accepts an optional `rest` client so it can be called during
    `ensure_session` before `backend` is fully wired (avoids a
    bootstrap-order issue).
    """
    client = rest or (backend.rest if backend is not None else None)
    if client is None:
        return
    resp = await client.human_api_participants.list_my_chat_participants(
        chat_id=session.room_id
    )
    for p in resp.data or []:
        pid = getattr(p, "id", None)
        name = getattr(p, "name", None)
        if pid and name:
            session.participants[str(pid)] = str(name)


def _msg_mentions_user(msg, session: Session) -> bool:
    """True if the incoming message has the session's user in mentions
    (either via the message's mentions metadata or as `@[[<user-id>]]`
    in the body content).
    """
    user_id = session.user_participant_id
    if not user_id:
        # We never captured the user id — be permissive so the chat
        # isn't silent. End-of-turn detection falls back to the
        # Twin-sender heuristic.
        return True

    mentions = getattr(msg, "mentions", None) or []
    for m in mentions:
        mid = getattr(m, "id", None) or (
            m.get("id") if isinstance(m, dict) else None
        )
        if mid and str(mid) == user_id:
            return True

    content = getattr(msg, "content", None) or ""
    return f"@[[{user_id}]]" in content


# ----- HTTP handlers -------------------------------------------------------


async def handle_chat(request: Request) -> Response:
    if backend is None:
        return JSONResponse({"error": "ui-backend not ready"}, status_code=503)

    body = await request.json()
    text = (body or {}).get("text")
    context_id = (body or {}).get("contextId") or str(uuid4())
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)

    session = await backend.ensure_session(context_id)

    async def gen():
        yield (
            f"event: room\n"
            f"data: {json.dumps({'contextId': context_id, 'roomId': session.room_id})}\n\n"
        )
        # Post the user turn AFTER the `room` event is flushed so the
        # UI knows the roomId before messages start arriving. We do
        # NOT add any user-@-tagged peers here — that's the Twin's
        # job. ui-backend only ever adds Digital-Twin to the room.
        await backend.post_user_turn(session, text)

        # 150s budget for the full turn. A multi-phase LLM flow
        # (plan → setup → delegate → wait for use-case agent → synthesize)
        # with the visible band_send_event "thinking" indicators
        # routinely runs to ~60-90s on the first turn. 60s was too
        # tight; 150s gives headroom without making a real failure
        # look like a hang.
        deadline = asyncio.get_running_loop().time() + 150
        while True:
            timeout = max(0.0, deadline - asyncio.get_running_loop().time())
            try:
                event_name, payload = await asyncio.wait_for(
                    session.waiting.get(), timeout=timeout
                )
            except asyncio.TimeoutError:
                yield (
                    f"event: error\n"
                    f"data: {json.dumps({'message': 'timeout'})}\n\n"
                )
                return
            yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
            if event_name == "done":
                return

    return StreamingResponse(gen(), media_type="text/event-stream")


async def handle_health(_request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "sessions": len(SESSIONS)})


# ----- Static assets + login page ------------------------------------------


def _frontend_dir() -> Path:
    return Path(os.getenv("FRONTEND_DIR", "/frontend"))


async def handle_root(_request: Request) -> Response:
    return FileResponse(_frontend_dir() / "index.html")


async def handle_login(_request: Request) -> Response:
    return FileResponse(_frontend_dir() / "login.html")


# ----- Main ----------------------------------------------------------------


def build_app() -> Starlette:
    fdir = _frontend_dir()
    routes = [
        Route("/healthz", handle_health, methods=["GET"]),
        Route("/chat", handle_chat, methods=["POST"]),
        Route("/", handle_root, methods=["GET"]),
        Route("/login", handle_login, methods=["GET"]),
        Mount("/", app=StaticFiles(directory=str(fdir), html=True)),
    ]
    return Starlette(routes=routes)


def main() -> None:
    load_dotenv()

    rest_url = _require("BAND_REST_URL")
    user_api_key = _require("BAND_USER_API_KEY")
    _require("BAND_WS_URL")  # consumed by _subscribe_room
    port = int(os.getenv("UI_BACKEND_PORT", "3100"))

    rest = AsyncRestClient(base_url=rest_url, api_key=user_api_key)

    global backend
    backend = UIBackend(rest=rest)

    logger.info("ui-backend starting on :%d (REST %s)", port, rest_url)
    uvicorn.run(build_app(), host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
