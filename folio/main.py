import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware

from . import __version__, db
from .config import settings
from .downloader import downloader
from .scanner import scanner
from .subsonic import router as subsonic_router
from .webapi import require_user, router as web_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.prepare()
    db.init()
    scanner.start()
    downloader.start()
    logging.getLogger("folio").info("Folio %s: music=%s data=%s", __version__, settings.music_dir, settings.data_dir)
    yield


app = FastAPI(title="Folio", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(subsonic_router)
app.include_router(web_router)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# Pages and lists shrink by about 75%. Songs and covers are compressed already, and must keep their
# length and byte ranges for seeking, so they are sent as they are.
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5,
                   exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/octet-stream"))


@app.middleware("http")
async def revalidate_static(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"  # always pick up a new version after an update
    return response


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}


@app.get("/", include_in_schema=False)
def index(_: str = Depends(require_user)):
    # Stamp the CSS/JS links with a hash of their contents: a browser that held on to an older
    # app.js after an update (seen in practice despite no-cache) now has to fetch the new one.
    html = (STATIC / "index.html").read_text()
    for name in ("app.js", "style.css"):
        digest = hashlib.sha1((STATIC / name).read_bytes()).hexdigest()[:10]
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={digest}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})
