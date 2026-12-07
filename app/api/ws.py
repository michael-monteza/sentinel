"""WebSocket ``/ws/logs/{run_id}``: replays stored events, then streams live ones.

The socket closes (code 1000) after the server's final event for the run.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.run_models import valid_run_id

log = logging.getLogger(__name__)
router = APIRouter()
UNKNOWN_RUN = 4404


@router.websocket("/ws/logs/{run_id}")
async def ws_logs(websocket: WebSocket, run_id: str) -> None:
    state = websocket.app.state
    await websocket.accept()
    if not valid_run_id(run_id) or await state.db.get_run(run_id) is None:
        await websocket.close(code=UNKNOWN_RUN, reason="unknown run")
        return
    queue = state.bus.subscribe(run_id)   # subscribe before replay: nothing falls in between
    receiver = None
    try:
        last_seq = 0
        for event in await state.db.events(run_id):
            await websocket.send_json(event)
            last_seq = event["seq"]
            if event.get("final"):
                await websocket.close()
                return
        while True:
            if receiver is None:   # one pending receive at a time: detects client disconnect
                receiver = asyncio.ensure_future(websocket.receive_text())
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                finished, receiver = receiver, None
                if getter not in done:
                    getter.cancel()
                finished.result()   # raises WebSocketDisconnect when the client left
                if getter not in done:
                    continue        # client messages (pings) are ignored
            event = getter.result()
            if event.get("seq", 0) <= last_seq:
                continue
            last_seq = event["seq"]
            await websocket.send_json(event)
            if event.get("final"):
                await websocket.close()
                return
    except WebSocketDisconnect:
        pass
    finally:
        if receiver is not None:
            receiver.cancel()
        state.bus.unsubscribe(run_id, queue)
