"""Local development server mirroring Vercel routing (/api/* -> FastAPI, /* -> public/)."""

import os
import webbrowser
from pathlib import Path

import uvicorn
from fastapi.staticfiles import StaticFiles

from api.index import fastapi_app as app

PUBLIC_DIR = Path(__file__).resolve().parent / "public"
app.mount("/", StaticFiles(directory=str(PUBLIC_DIR), html=True), name="public")

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    url = f"http://127.0.0.1:{port}/admin.html"
    print(f"Đang chạy Phòng Thi Online tại http://127.0.0.1:{port}")
    print(f"Trang Giáo viên: {url}")
    if os.environ.get("NO_BROWSER") != "1":
        webbrowser.open(url)
    uvicorn.run(app, host="127.0.0.1", port=port)
