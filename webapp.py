import asyncio
import json
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pathlib import Path

PAGE = Path(__file__).parent / "static" / "index.html"


def create_app(db):
    app = FastAPI(title="CHILLI QUESTIONS")

    @app.get("/", response_class=HTMLResponse)
    async def home():
        return HTMLResponse(PAGE.read_text(encoding="utf-8"))

    @app.get("/api/state")
    async def state():
        return JSONResponse(await db.get_site_state())

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                payload = await db.get_site_state()
                await ws.send_text(json.dumps(payload, ensure_ascii=False))
                await asyncio.sleep(1.5)
        except WebSocketDisconnect:
            pass
        except Exception:
            # The client reconnects automatically; avoid an unhandled server traceback.
            try:
                await ws.close()
            except Exception:
                pass

    return app
