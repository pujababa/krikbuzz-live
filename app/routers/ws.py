from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, WebSocketException, status
from sqlalchemy import select

from app.auth import get_ws_user
from app.database import SessionLocal
from app.models import Ball, Match
from app.services.cricket import ball_to_event
from app.services.ws_manager import ws_manager

router = APIRouter(tags=["websocket"])


@router.websocket("/ws")
async def match_websocket(
    websocket: WebSocket,
    matchId: str = Query(default="demo"),
    since: int = Query(default=0, ge=0),
):
    db = SessionLocal()
    last_sent_seq = since
    try:
        user = get_ws_user(websocket, db)
        if user is None:
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION, reason="Authentication required")

        await websocket.accept()
        match = db.get(Match, matchId)
        if match is None:
            await websocket.send_json({"type": "error", "detail": f"Match '{matchId}' not found"})
            await websocket.close(code=1008)
            return

        # Register in replaying mode BEFORE querying DB so any ball broadcast during replay is buffered
        await ws_manager.register(matchId, websocket, last_sent_seq, replaying=True)

        # Replay missed balls in strictly increasing seq order BEFORE live events
        missed_balls = list(
            db.scalars(
                select(Ball)
                .where(Ball.match_id == matchId, Ball.seq > since)
                .order_by(Ball.seq.asc())
            )
        )
    finally:
        db.close()

    try:
        for ball in missed_balls:
            event = ball_to_event(ball).model_dump(mode="json")
            await websocket.send_json(event)
            last_sent_seq = ball.seq

        await ws_manager.finish_replay(matchId, websocket, last_sent_seq)

        while True:
            # Keep connection open and handle optional client pings
            data = await websocket.receive_text()
            if data.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        await ws_manager.unregister(matchId, websocket)
    except Exception:
        await ws_manager.unregister(matchId, websocket)
