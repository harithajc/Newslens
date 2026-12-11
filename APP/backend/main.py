"""NewsLens API for generating PanelPulse comics."""
from __future__ import annotations

import hashlib
import json
import logging
import sys
from pathlib import Path
from threading import Lock
from typing import Dict, List, Literal, Optional
from uuid import uuid4

from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .database import (
    get_story_by_id,
    get_story_ids,
    get_stories,
    migrate_published_dates,
    migrate_story_text,
    save_stories,
)
from .fetch_news import fetch_all_feeds
from .ranker import rank_articles
from .story_text import is_comic_available

# ---- Find the two comic generators (original and v2) ----
PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
COMIC_ROOT = PROJECT_ROOT / "PanelPulse_ComicGenerator"
if str(COMIC_ROOT) not in sys.path:
    sys.path.insert(0, str(COMIC_ROOT))

from Generator.comic_generator import ComicGenerator, ComicInput  # noqa: E402

V2_ROOT = PROJECT_ROOT / "PanelPulse_v2"
if str(V2_ROOT) not in sys.path:
    sys.path.insert(0, str(V2_ROOT))

import comic as comic_v2  # noqa: E402
import cf_comic_generator as comic_v2_cf  # noqa: E402
import comic_v3  # noqa: E402

load_dotenv()


# ---- Request and response shapes ----
ComicStyle = Literal["comic_strip", "editorial", "auto"]
RenderedComicStyle = Literal["comic_strip", "editorial"]


class ComicRequest(BaseModel):
    """Story facts accepted by the comic generator."""

    headline: str = Field(..., min_length=1, max_length=300)
    summary: str = Field(default="", max_length=2000)  # can be empty
    source_url: str = Field(default="", max_length=2048)
    style: ComicStyle = "auto"


class PanelResponse(BaseModel):
    title: str
    caption: str
    dialogue: str


class ComicResponse(BaseModel):
    comic_url: str
    used_image_provider: bool
    panels: List[PanelResponse]


class V2ComicResponse(ComicResponse):
    sensitive: bool
    style: RenderedComicStyle


# ---- App setup ----
OUTPUT_DIR = COMIC_ROOT / "output"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
V2_CACHE_ROOT = V2_ROOT / "generated_cache"
V2_GENERATOR_CACHE_ROOT = V2_ROOT / "cache"
V2_COMIC_CACHE_DIR = V2_CACHE_ROOT / "comics"
V2_COMIC_METADATA_DIR = V2_CACHE_ROOT / "comic_metadata"
V2_COMIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
V2_COMIC_METADATA_DIR.mkdir(parents=True, exist_ok=True)
REFRESH_MINUTES = 30
generator = ComicGenerator(output_dir=OUTPUT_DIR)
scheduler = BackgroundScheduler()
v2_lock = Lock()  # Serialize comic-strip generation and its shared cache writes.
story_comic_cache_lock = Lock()
logger = logging.getLogger(__name__)

app = FastAPI(title="NewsLens API", version="0.1.0")

# CORS allows the local frontend and file:// demo pages to call this API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000", "http://localhost:8000", "null",
        "http://127.0.0.1:5500", "http://localhost:5500",
        "http://127.0.0.1:5173", "http://localhost:5173",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")
app.mount("/comics", StaticFiles(directory=OUTPUT_DIR), name="comics")
app.mount(
    "/cached-comics",
    StaticFiles(directory=V2_COMIC_CACHE_DIR),
    name="cached-comics",
)


# ---- News refresh (manual and every 30 minutes) ----
def refresh_news() -> Dict[str, int]:
    """Fetch and save headlines, then print the refresh result."""
    stories = fetch_all_feeds(
        limit=None,
        existing_story_ids=get_story_ids(),
    )
    saved = save_stories(stories)
    print(
        f"News refresh: fetched={len(stories)}, saved={saved}",
        flush=True,
    )
    return {"fetched": len(stories), "saved": saved}


@app.on_event("startup")
def start_scheduler() -> None:
    """Clean old data, then start automatic headline refreshes."""
    migrate_published_dates()
    migrate_story_text()
    scheduler.add_job(
        refresh_news,
        "interval",
        minutes=REFRESH_MINUTES,
        id="news-refresh",
        replace_existing=True,
    )
    scheduler.start()


@app.on_event("shutdown")
def stop_scheduler() -> None:
    """Stop automatic headline refreshes."""
    if scheduler.running:
        scheduler.shutdown(wait=False)


# ---- Basic routes ----
@app.get("/", response_class=FileResponse)
def root() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/demo", response_class=FileResponse)
def demo() -> FileResponse:
    return FileResponse(Path(__file__).with_name("newslens_demo.html"))


@app.get("/health")
def health() -> Dict[str, str]:
    return {"status": "ok"}


# ---- Stories ----
@app.get("/api/stories")
def read_stories(limit: int = 50, section: Optional[str] = None) -> List[Dict[str, object]]:
    """Return stories saved in the database, with comic flags."""
    enriched_stories = []
    for story in get_stories(limit, section):
        headline = story.get("title", "")
        summary = story.get("summary", "")
        enriched_stories.append(
            {
                **story,
                "comic_available": is_comic_available(headline, summary),
                "sensitive": comic_v2.is_sensitive(headline, summary),
            }
        )
    return rank_articles(enriched_stories)


@app.post("/api/refresh")
def refresh_stories() -> Dict[str, int]:
    """Fetch Times of India headlines and save new stories."""
    return refresh_news()


# ---- Original comic generator ----
def make_comic(headline: str, summary: str, source_url: str) -> ComicResponse:
    """Create a comic using the same logic for stories and manual requests."""
    headline = headline.strip()
    summary = summary.strip()
    normalized_headline = " ".join(headline.casefold().split())
    normalized_summary = " ".join(summary.casefold().split())
    if not summary or normalized_summary == normalized_headline:
        summary = "Open the source link for the full story."
    try:
        result = generator.generate(
            ComicInput(headline, summary, source_url),
            filename=f"{uuid4().hex}.png",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Unable to save comic output") from exc

    return ComicResponse(
        comic_url=f"/comics/{result.output_path.name}",
        used_image_provider=result.used_image_provider,
        panels=[
            PanelResponse(
                title=panel.title,
                caption=panel.caption,
                dialogue=panel.dialogue,
            )
            for panel in result.panels
        ],
    )


@app.post("/api/comics", response_model=ComicResponse, status_code=201)
def create_comic(request: ComicRequest) -> ComicResponse:
    """Create a comic from a manual headline and summary."""
    return make_comic(request.headline, request.summary, request.source_url)


@app.post("/api/stories/{story_id}/comic", response_model=ComicResponse, status_code=201)
def create_story_comic(story_id: str) -> ComicResponse:
    """Create a comic from a saved news story."""
    story = get_story_by_id(story_id)
    if story is None:
        raise HTTPException(status_code=404, detail="Story not found")

    title = story.get("title", "")
    summary = story.get("summary", "").strip() or title
    return make_comic(title, summary, story.get("link", ""))


# ---- PanelPulse v2 comic generators ----
def _render_v2_comic(
    headline: str,
    summary: str,
    source_url: str,
    style: ComicStyle,
    story_id: str,
    output_path: Path,
    comic_url: str,
    force_refresh: bool = False,
) -> V2ComicResponse:
    """Render the requested style, using editorial art for automatic fallback."""
    use_comic_strip = style == "comic_strip" or (
        style == "auto" and is_comic_available(headline, summary)
    )
    if use_comic_strip:
        try:
            with v2_lock:
                result = comic_v2_cf.generate_cf_comic(
                    f"{story_id}:comic_strip",
                    headline,
                    summary,
                    source_url,
                    cache_dir=V2_GENERATOR_CACHE_ROOT,
                    force_refresh=force_refresh,
                )
            result.image.save(output_path, format="PNG")
            return V2ComicResponse(
                comic_url=comic_url,
                used_image_provider=result.used_image_provider,
                panels=[
                    PanelResponse(
                        title=panel_title,
                        caption=panel.caption or "",
                        dialogue=panel.dialogue,
                    )
                    for panel_title, panel in zip(
                        ("HOOK", "CORE FACT", "KEY IMPACT", "CLOSER"),
                        result.panels,
                    )
                ],
                sensitive=comic_v2.is_sensitive(headline, summary),
                style="comic_strip",
            )
        except Exception as exc:
            logger.exception(
                "Comic strip generation failed for story %s",
                story_id,
            )
            if style != "auto":
                raise HTTPException(
                    status_code=500,
                    detail="Unable to generate comic strip",
                ) from exc
            logger.warning("Falling back to editorial comic for story %s", story_id)

    try:
        script = comic_v3.generate_comic_script_v3(headline, summary, "")
        scenes = comic_v3.select_scene_paths_v3(headline, summary, "", script)
        comic_v3.render_comic_v3(script, scenes, output_path)
        raw_panels = script.get("panels")
        if not isinstance(raw_panels, list) or len(raw_panels) != 4:
            raise ValueError("Editorial generator returned invalid panel data")
        panel_titles = ("HOOK", "KEY FACT", "CONTEXT", "TAKEAWAY")
        panels = []
        for panel_title, panel in zip(panel_titles, raw_panels):
            if not isinstance(panel, dict):
                raise ValueError("Editorial generator returned invalid panel data")
            dialogue = panel.get("bubble_text")
            caption = panel.get("bottom_caption", dialogue)
            if not isinstance(dialogue, str) or not isinstance(caption, str):
                raise ValueError("Editorial generator returned invalid panel text")
            panels.append(
                PanelResponse(
                    title=panel_title,
                    caption=caption,
                    dialogue=dialogue,
                )
            )
    except Exception as exc:
        logger.exception("Editorial comic generation failed for story %s", story_id)
        raise HTTPException(
            status_code=500,
            detail="Unable to generate editorial comic",
        ) from exc

    return V2ComicResponse(
        comic_url=comic_url,
        used_image_provider=False,
        panels=panels,
        sensitive=comic_v2.is_sensitive(headline, summary),
        style="editorial",
    )


@app.post("/api/v2/comics", response_model=V2ComicResponse, status_code=201)
def create_comic_v2(request: ComicRequest) -> V2ComicResponse:
    """Create a comic from a manual headline and summary."""
    filename = f"{uuid4().hex}.png"
    manual_id = hashlib.sha256(
        f"{request.headline}\n{request.summary}\n{request.source_url}".encode("utf-8")
    ).hexdigest()
    return _render_v2_comic(
        request.headline,
        request.summary,
        request.source_url,
        request.style,
        f"manual-{manual_id}",
        OUTPUT_DIR / filename,
        f"/comics/{filename}",
    )


@app.post("/api/v2/stories/{story_id}/comic", response_model=V2ComicResponse, status_code=201)
def create_story_comic_v2(
    story_id: str,
    force_refresh: bool = False,
    style: ComicStyle = "auto",
) -> V2ComicResponse:
    """Return a style-specific cached comic or generate one from a saved story."""
    story = get_story_by_id(story_id)
    if story is None:
        raise HTTPException(status_code=404, detail="Story not found")
    title = story.get("title", "")
    summary = story.get("summary", "")
    source_url = story.get("link", "")
    cache_hash = hashlib.sha256(f"{story_id}:{style}".encode("utf-8")).hexdigest()
    image_path = V2_COMIC_CACHE_DIR / f"{cache_hash}_{style}.png"
    metadata_path = V2_COMIC_METADATA_DIR / f"{cache_hash}_{style}.json"
    comic_url = f"/cached-comics/{image_path.name}"

    with story_comic_cache_lock:
        if not force_refresh:
            cached = _load_cached_story_comic(image_path, metadata_path, comic_url)
            if cached is not None:
                return cached

        response = _render_v2_comic(
            title,
            summary,
            source_url,
            style,
            story_id,
            image_path,
            comic_url,
            force_refresh,
        )
        _save_story_comic_metadata(metadata_path, response)
        return response


def _load_cached_story_comic(
    image_path: Path, metadata_path: Path, comic_url: str
) -> Optional[V2ComicResponse]:
    if not image_path.is_file() or not metadata_path.is_file():
        return None
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        raw_panels = payload["panels"]
        if not isinstance(raw_panels, list) or not all(
            isinstance(panel, dict)
            and all(
                isinstance(panel.get(field), str)
                for field in ("title", "caption", "dialogue")
            )
            for panel in raw_panels
        ):
            raise ValueError("Cached comic panel metadata is invalid")
        style = payload["style"]
        if style not in ("comic_strip", "editorial"):
            raise ValueError("Cached comic style is invalid")
        return V2ComicResponse(
            comic_url=comic_url,
            used_image_provider=bool(payload["used_image_provider"]),
            panels=[PanelResponse(**panel) for panel in raw_panels],
            sensitive=bool(payload["sensitive"]),
            style=style,
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        logger.warning(
            "Ignoring invalid cached comic metadata %s: %s",
            metadata_path,
            error,
        )
        return None


def _save_story_comic_metadata(
    metadata_path: Path, response: V2ComicResponse
) -> None:
    payload = {
        "used_image_provider": response.used_image_provider,
        "sensitive": response.sensitive,
        "style": response.style,
        "panels": [
            {
                "title": panel.title,
                "caption": panel.caption,
                "dialogue": panel.dialogue,
            }
            for panel in response.panels
        ],
    }
    metadata_path.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )