"""
Rider Co-Pilot custom UI server.

Serves static/index.html and bridges the browser (mic audio + camera frames)
to the existing `rider_copilot` ADK agent over a WebSocket, streaming Gemini's
voice back. The agent code itself is reused unchanged from ./rider_copilot.
"""
import asyncio
import base64
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / "rider_copilot" / ".env")  # harmless on Cloud Run (env vars win)

from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from google.adk.agents import LiveRequestQueue  # noqa: E402
from google.adk.agents.run_config import RunConfig  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.cloud import firestore  # noqa: E402
from google.genai import types  # noqa: E402

from rider_copilot.agent import root_agent  # noqa: E402

APP_NAME = "rider_copilot"
STATIC_DIR = BASE_DIR / "static"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("rider_ui")

app = FastAPI(title="Rider Co-Pilot UI")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
db = firestore.Client()


# ---------------------------------------------------------------- pages / api
@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/api/status/{order_id}")
async def order_status(order_id: str):
    """Live snapshot of one order + its rider + claim, for the status strip."""
    snap = db.collection("orders").document(order_id).get()
    if not snap.exists:
        return JSONResponse({"error": "order not found"}, status_code=404)
    order = snap.to_dict() or {}
    rider = (db.collection("riders").document(order.get("rider_id", "R-109")).get().to_dict()) or {}
    claim_snap = db.collection("claims").document(f"CLM-{order_id}").get()
    return {
        "order_id": order_id,
        "status": order.get("status"),
        "items": [i.get("name") for i in order.get("items", [])],
        "otp_verified": bool(order.get("otp_verified", False)),
        "geofence_locked": rider.get("geofence_locked"),
        "wallet_balance_inr": rider.get("wallet_balance_inr"),
        "claim": claim_snap.to_dict() if claim_snap.exists else None,
    }


# ---------------------------------------------------------------- live bridge
async def start_agent_session(user_id: str):
    runner = InMemoryRunner(agent=root_agent, app_name=APP_NAME)
    session = await runner.session_service.create_session(app_name=APP_NAME, user_id=user_id)
    run_config = RunConfig(
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )
    queue = LiveRequestQueue()
    events = runner.run_live(
        user_id=user_id,
        session_id=session.id,
        live_request_queue=queue,
        run_config=run_config,
    )
    return runner, events, queue


def _jsonable(obj):
    try:
        json.dumps(obj)
        return obj
    except TypeError:
        return str(obj)


async def agent_to_client(ws: WebSocket, events):
    async for event in events:
        if event.turn_complete or event.interrupted:
            await ws.send_text(json.dumps({
                "type": "control",
                "turn_complete": bool(event.turn_complete),
                "interrupted": bool(event.interrupted),
            }))
            continue
        content = event.content
        if not content or not content.parts:
            continue
        role = getattr(content, "role", None) or "model"
        for part in content.parts:
            inline = getattr(part, "inline_data", None)
            if inline and inline.mime_type and inline.mime_type.startswith("audio/pcm") and inline.data:
                await ws.send_text(json.dumps({
                    "type": "audio",
                    "data": base64.b64encode(inline.data).decode("ascii"),
                }))
                continue
            fc = getattr(part, "function_call", None)
            if fc:
                await ws.send_text(json.dumps({
                    "type": "tool_call",
                    "name": fc.name,
                    "args": _jsonable(dict(fc.args or {})),
                }))
                continue
            fr = getattr(part, "function_response", None)
            if fr:
                await ws.send_text(json.dumps({
                    "type": "tool_result",
                    "name": fr.name,
                    "result": _jsonable(dict(fr.response or {})),
                }))
                continue
            text = getattr(part, "text", None)
            if text:
                await ws.send_text(json.dumps({
                    "type": "transcript",
                    "role": "user" if role == "user" else "agent",
                    "text": text,
                    "partial": bool(getattr(event, "partial", False)),
                }))


async def client_to_agent(ws: WebSocket, queue: LiveRequestQueue):
    while True:
        raw = await ws.receive_text()
        msg = json.loads(raw)
        kind = msg.get("type")
        if kind == "audio":
            queue.send_realtime(types.Blob(
                data=base64.b64decode(msg["data"]), mime_type="audio/pcm;rate=16000"))
        elif kind == "image":
            queue.send_realtime(types.Blob(
                data=base64.b64decode(msg["data"]), mime_type="image/jpeg"))
        elif kind == "text":
            queue.send_content(types.Content(
                role="user", parts=[types.Part.from_text(text=msg["text"])]))
        else:
            log.warning("unknown client message type: %s", kind)


@app.websocket("/ws/{user_id}")
async def websocket_endpoint(ws: WebSocket, user_id: str):
    await ws.accept()
    log.info("client connected: %s", user_id)
    runner = None
    queue = None
    try:
        runner, events, queue = await start_agent_session(user_id)
        await ws.send_text(json.dumps({"type": "ready"}))
        t_out = asyncio.create_task(agent_to_client(ws, events))
        t_in = asyncio.create_task(client_to_agent(ws, queue))
        done, pending = await asyncio.wait({t_out, t_in}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        for t in done:
            exc = t.exception()
            if exc and not isinstance(exc, WebSocketDisconnect):
                log.exception("session error", exc_info=exc)
                try:
                    await ws.send_text(json.dumps({"type": "error", "message": str(exc)[:300]}))
                except Exception:
                    pass
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # surface startup errors to the page
        log.exception("failed to start session")
        try:
            await ws.send_text(json.dumps({"type": "error", "message": str(exc)[:300]}))
        except Exception:
            pass
    finally:
        if queue:
            queue.close()
        log.info("client disconnected: %s", user_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
