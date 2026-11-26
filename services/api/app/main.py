"""FastAPI entry point for the support-agent brain (chat SSE, live voice, observability)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from pydantic import BaseModel, Field
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sse_starlette.sse import EventSourceResponse

from .agent.graph import Deps, build_graph
from .config import SERVICE_DIR, get_settings
from .crm import CRM
from .db import close_pool, ensure_schema, get_pool, open_pool
from .llm.models import model_chain
from .llm.quota import status as quota_status
from .rag.embed import warm_up
from .resilience import ChaosFlags, load_flags, save_flags
from .turns import TurnRequest, TurnRunner
from .voice import mirror_to_call, voice_socket

log = logging.getLogger(__name__)
settings = get_settings()
limiter = Limiter(key_func=get_remote_address)
SESSION_ID = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    pool = await open_pool()
    if pool is not None:
        await ensure_schema(pool)
        checkpointer: Any = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        await checkpointer.setup()
    else:
        log.warning("no database: using in-memory checkpoints (sessions reset on restart)")
        checkpointer = InMemorySaver()
    crm = CRM.load()
    app.state.crm = crm
    app.state.runner = TurnRunner(build_graph(checkpointer), Deps(crm=crm))
    # Load the ONNX embedder + reranker off the event loop so the first question isn't slow.
    app.state.warmup = asyncio.get_running_loop().run_in_executor(None, warm_up)
    yield
    await close_pool()


app = FastAPI(title="Acme Cloud Support Agent", version="1.0.0", lifespan=lifespan)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PUT"],
    allow_headers=["*"],
    expose_headers=["x-vercel-ai-ui-message-stream"],
)


def _runner(request: Request) -> TurnRunner:
    return request.app.state.runner


def sse(parts: AsyncGenerator[dict[str, Any], None]) -> EventSourceResponse:
    """AI SDK v7 UI message stream over SSE."""

    async def body() -> AsyncGenerator[dict[str, str], None]:
        async with aclosing(parts):  # a dropped client cancels the turn and frees the session at once
            async for part in parts:
                yield {"data": json.dumps(part, default=str)}
        yield {"data": "[DONE]"}

    return EventSourceResponse(body(), ping=10, headers={
        "x-vercel-ai-ui-message-stream": "v1", "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


class ChatBody(BaseModel):
    session_id: str = SESSION_ID
    text: str = Field(default="", max_length=2000)
    message_id: str | None = Field(default=None, max_length=80)
    resume: dict[str, Any] | None = None  # {"approved": bool} from the Confirm card


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    """Liveness + configuration summary; the web app pings it on load to wake the service."""
    return {
        "status": "ok", "version": app.version, "database": get_pool() is not None,
        "planner_models": [r.label for r in model_chain(settings.planner_models)],
        "answer_models": [r.label for r in model_chain(settings.answer_models)],
        "decision_model": settings.decision_model if settings.google_api_key else None,
        "voice": "deepgram-flux+aura" if settings.deepgram_api_key else None,
        "quota": quota_status(),
    }


@app.post("/v1/chat")
@limiter.limit(f"{settings.rate_limit_per_minute}/minute")
async def chat(request: Request, body: ChatBody) -> EventSourceResponse:
    text = body.text.strip()
    if not text and body.resume is None:
        raise HTTPException(400, "text or resume is required")
    turn = TurnRequest(session_id=body.session_id, text=text, channel="chat",
                       message_id=body.message_id or f"msg_{uuid.uuid4().hex[:12]}", resume=body.resume)
    return sse(mirror_to_call(body.session_id, _runner(request).run(turn)))


@app.websocket("/v1/voice/ws")
async def voice_ws(websocket: WebSocket, session_id: str) -> None:
    """Live voice: mic PCM in, the brain's replies spoken back (Deepgram Flux + Aura; see voice.py)."""
    await voice_socket(websocket, session_id, websocket.app.state.runner)


@app.get("/v1/sessions/{session_id}")
async def session(request: Request, session_id: str) -> dict[str, Any]:
    return await _runner(request).snapshot(session_id)


@app.get("/v1/sessions/{session_id}/traces")
async def traces(request: Request, session_id: str) -> list[dict[str, Any]]:
    return await _runner(request).traces(session_id)


@app.get("/v1/sessions/{session_id}/chaos")
async def get_chaos(session_id: str) -> dict[str, bool]:
    return (await load_flags(session_id)).to_dict()


@app.put("/v1/sessions/{session_id}/chaos")
async def put_chaos(session_id: str, flags: dict[str, bool]) -> dict[str, bool]:
    unknown = set(flags) - set(ChaosFlags().to_dict())
    if unknown:
        raise HTTPException(400, f"unknown flags: {sorted(unknown)}")
    return (await save_flags(session_id, **flags)).to_dict()


@app.get("/v1/demo/personas")
async def personas(request: Request) -> list[dict[str, Any]]:
    return request.app.state.crm.personas()


# The built web UI (static files), copied into the production image. Mounted last, so every API route above wins;
# in development the UI runs on `next dev` instead and this folder doesn't exist.
WEB_DIR = SERVICE_DIR / "web"
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
