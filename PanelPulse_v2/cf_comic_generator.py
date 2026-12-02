"""Generate four-panel comics with Cloudflare FLUX and Pillow-rendered text."""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import html
import io
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parent
SCENE_ART_DIR = ROOT / "scene_art"
CACHE_DIR = ROOT / "generated_cache"
API_URL = (
    "https://api.cloudflare.com/client/v4/accounts/"
    "{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
)

PANEL_SIZE = (600, 420)
MARGIN = 24
GUTTER = 16
HEADER_HEIGHT = 72
CANVAS_SIZE = (
    MARGIN * 2 + PANEL_SIZE[0] * 2 + GUTTER,
    MARGIN * 2 + PANEL_SIZE[1] * 2 + GUTTER + HEADER_HEIGHT,
)
MASCOT_SCENES = ("newspaper", "magnifier", "newspaper_calm", "closing_calm")
MASCOT_CROP_RIGHT = {
    "newspaper": 0.55,
    "magnifier": 0.53,
    "newspaper_calm": 0.68,
    "closing_calm": 0.67,
}
MASCOT_SIZE = (320, 390)
MASCOT_MOUTH = (235, 195)

TOPIC_SCENES = {
    "health": ("health", ("health", "hospital", "doctor", "vaccine", "patient")),
    "weather": ("weather", ("rain", "flood", "storm", "weather", "monsoon")),
    "school": ("school", ("school", "college", "student", "university", "exam")),
    "law": ("law", ("court", "judge", "verdict", "ruling", "law")),
    "sports": ("sports", ("cricket", "match", "tournament", "goal", "medal")),
    "money": ("money", ("price", "rupee", "inflation", "economy", "tax", "debt")),
    "transport": ("transport", ("flight", "train", "metro", "airport", "traffic")),
    "warning": ("warning", ("accident", "crash", "fire", "blast", "earthquake")),
}
SCENE_EXTENSIONS = (".jpeg", ".jpg", ".png", ".webp")
COLORS = {
    "ink": "#202833",
    "cream": "#FFF9E9",
    "blue": "#8ED8F8",
    "yellow": "#FFD84D",
    "red": "#E84B4B",
}

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


@dataclass(frozen=True)
class Panel:
    dialogue: str
    prompt: str
    caption: Optional[str] = None


@dataclass(frozen=True)
class ComicResult:
    image: Image.Image
    used_image_provider: bool
    panels: tuple[Panel, ...]
    banner_title: str


class CloudflareComicGenerator:
    """Render a comic, reusing per-story FLUX images when they are cached."""

    def __init__(
        self,
        cache_dir: str | Path = CACHE_DIR,
        scene_art_dir: str | Path = SCENE_ART_DIR,
        account_id: Optional[str] = None,
        api_token: Optional[str] = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.scene_art_dir = Path(scene_art_dir)
        self.account_id = (
            account_id
            if account_id is not None
            else os.getenv("CLOUDFLARE_ACCOUNT_ID")
        )
        self.api_token = (
            api_token
            if api_token is not None
            else os.getenv("CLOUDFLARE_API_TOKEN")
        )

    def generate(
        self,
        story_id: str,
        headline: str,
        summary: str = "",
        source_url: str = "",
    ) -> ComicResult:
        if not story_id.strip():
            raise ValueError("story_id must not be empty")
        clean_headline = _clean_text(headline)
        if not clean_headline:
            raise ValueError("headline must not be empty")

        clean_summary = _clean_text(summary)
        panels = _build_panels(clean_headline, clean_summary)
        banner_title = _banner_title(clean_headline)
        story_key = hashlib.sha256(story_id.encode("utf-8")).hexdigest()
        backgrounds = []
        used_provider = False
        mascots = self._load_mascot_cutouts()

        for index, panel in enumerate(panels):
            background = self._cached_image(story_key, index)
            if background is None:
                background = self._cloudflare_image(panel.prompt)
                if background is not None:
                    self._save_cached_image(story_key, index, background)
                    used_provider = True
                else:
                    background = _draw_local_background(
                        index,
                        clean_headline,
                        clean_summary,
                    )
            backgrounds.append(background)

        return ComicResult(
            image=_compose(backgrounds, mascots, panels, banner_title, source_url),
            used_image_provider=used_provider,
            panels=tuple(panels),
            banner_title=banner_title,
        )

    def _cached_image(self, story_key: str, panel_index: int) -> Optional[Image.Image]:
        path = self.cache_dir / story_key / f"background_{panel_index + 1}.png"
        if not path.is_file():
            return None
        try:
            with Image.open(path) as cached:
                return cached.convert("RGB")
        except OSError:
            return None

    def _cloudflare_image(self, prompt: str) -> Optional[Image.Image]:
        missing_settings = [
            setting
            for setting, value in (
                ("CLOUDFLARE_ACCOUNT_ID", self.account_id),
                ("CLOUDFLARE_API_TOKEN", self.api_token),
            )
            if not value
        ]
        if missing_settings:
            print(
                "Cloudflare Workers AI not called: missing required .env setting(s): "
                + ", ".join(missing_settings),
                flush=True,
            )
            return None

        response = None
        try:
            response = requests.post(
                API_URL.format(account_id=self.account_id),
                headers={"Authorization": f"Bearer {self.api_token}"},
                json={"prompt": prompt, "steps": 4},
                timeout=120,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("success") is False:
                _print_cloudflare_error(response, payload=payload)
                return None
            encoded_image = payload["result"]["image"]
            image_bytes = base64.b64decode(encoded_image, validate=True)
            with Image.open(io.BytesIO(image_bytes)) as generated:
                if generated.format not in ("PNG", "JPEG"):
                    raise ValueError(
                        f"Expected a PNG or JPEG image, received {generated.format!r}"
                    )
                return generated.convert("RGB")
        except requests.HTTPError as error:
            error_response = error.response or response
            _print_cloudflare_error(error_response, fallback_message=str(error))
            return None
        except requests.RequestException as error:
            error_response = error.response or response
            _print_cloudflare_error(error_response, fallback_message=str(error))
            return None
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            binascii.Error,
            OSError,
        ) as error:
            _print_cloudflare_error(
                response,
                fallback_message=f"Invalid Cloudflare image response: {error}",
            )
            return None

    def _save_cached_image(self, story_key: str, panel_index: int, image: Image.Image) -> None:
        folder = self.cache_dir / story_key
        folder.mkdir(parents=True, exist_ok=True)
        image.save(folder / f"background_{panel_index + 1}.png", format="PNG")

    def _load_mascot_cutouts(self) -> list[Image.Image]:
        cutout_dir = self.cache_dir / "mascot_cutouts"
        cutouts = []
        for scene in MASCOT_SCENES:
            cache_path = cutout_dir / f"{scene}.png"
            cutout = None
            if cache_path.is_file():
                try:
                    with Image.open(cache_path) as cached:
                        cutout = cached.convert("RGBA")
                except OSError:
                    cutout = None
            if cutout is None or cutout.getchannel("A").getbbox() is None:
                source_path = _scene_path(self.scene_art_dir, scene)
                if source_path is not None:
                    try:
                        cutout = _extract_mascot_cutout(source_path, scene)
                    except OSError:
                        cutout = None
                if cutout is None or cutout.getchannel("A").getbbox() is None:
                    cutout = _draw_local_robot()
                cutout_dir.mkdir(parents=True, exist_ok=True)
                cutout.save(cache_path, format="PNG")
            cutouts.append(cutout)
        return cutouts


def _clean_text(value: str) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]*>", " ", text)
    return " ".join(text.split())


def _topic_scene(text: str) -> str:
    lowered = text.casefold()
    best_scene = "magnifier"
    best_score = 0
    for scene, words in TOPIC_SCENES.values():
        score = sum(
            len(re.findall(r"\b" + re.escape(word) + r"s?\b", lowered))
            for word in words
        )
        if score > best_score:
            best_scene, best_score = scene, score
    return best_scene


def _scene_path(scene_art_dir: Path, scene: str) -> Optional[Path]:
    for extension in SCENE_EXTENSIONS:
        candidate = scene_art_dir / f"{scene}{extension}"
        if candidate.is_file():
            return candidate
    return None


def _remove_corner_background(image: Image.Image, threshold: int = 48) -> Image.Image:
    image = image.convert("RGBA")
    width, height = image.size
    edge_points = []
    for x in range(0, width, 48):
        edge_points.extend(((x, 0), (x, height - 1)))
    for y in range(0, height, 48):
        edge_points.extend(((0, y), (width - 1, y)))

    for point in edge_points:
        if image.getpixel(point)[3] != 0:
            ImageDraw.floodfill(image, point, (0, 0, 0, 0), thresh=threshold)
    return image


def _extract_mascot_cutout(source_path: Path, scene: str) -> Image.Image:
    with Image.open(source_path) as source:
        image = _remove_corner_background(source)
    right = int(image.width * MASCOT_CROP_RIGHT[scene])
    cropped = image.crop((0, 0, right, image.height))
    bounds = cropped.getchannel("A").getbbox()
    if bounds is None:
        return _draw_local_robot()
    return cropped.crop(bounds)


def _build_panels(headline: str, summary: str) -> list[Panel]:
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+", summary)
        if sentence.strip()
        and sentence.casefold() != headline.casefold()
        and sentence[-1] in ".!?"
        and 6 <= len(sentence.split()) <= 10
    ]
    key_fact = (
        sentences[0]
        if sentences
        else "The report explains the latest development clearly."
    )
    context = (
        sentences[1]
        if len(sentences) > 1
        else "The article gives readers more useful context."
    )
    topic = _topic_scene(f"{headline} {summary}")
    props = {
        "health": "a small first-aid kit with a simple red cross",
        "weather": "a rounded rain cloud and a few bright raindrops",
        "school": "a neat stack of colorful books and a pencil",
        "law": "a simple balanced set of scales",
        "sports": "a cricket ball beside a plain wooden bat",
        "money": "a small stack of shiny coins beside a coin jar",
        "warning": "a small yellow caution cone",
        "transport": "a clean, simple city bus",
        "magnifier": "a rolled newspaper and a magnifying glass",
    }
    panel_scenes = (
        "a sunny neighborhood street",
        "a bright city corner",
        "a warm, uncluttered studio backdrop",
        "a cheerful sidewalk beside simple buildings",
    )
    prop = props[topic]
    dialogues = (
        "Here's the latest development in today's news.",
        key_fact,
        context,
        "Readers can explore the full story at the source.",
    )
    return [
        Panel(
            dialogue=dialogues[index],
            prompt=(
                "2D flat vector webcomic background, bright sky-blue sky with "
                "soft stylized city buildings and yellow sidewalk (or warm "
                "sunny-yellow studio backdrop), thick clean black ink outlines, "
                "cel-shaded vibrant colors, "
                f"{panel_scenes[index]}, {prop} positioned on the lower-right "
                "side of the panel; keep the left half open and uncluttered for "
                "the mascot; strictly no robots, no characters, no people, "
                "no faces, no text, no words, no letters, no speech bubbles, "
                "no captions, no borders"
            ),
            caption="KEY FACT" if index == 1 else "READ MORE" if index == 3 else None,
        )
        for index in range(4)
    ]


def _banner_title(headline: str) -> str:
    words = [word.strip(".,:;!?()[]{}\"'") for word in headline.split()]
    words = [word for word in words if word]
    title_words = words[:3]
    if len(title_words) < 3:
        title_words.extend(("News", "Update")[: 3 - len(title_words)])
    return " ".join(title_words).title()


def _cloudflare_error_body(response, payload=None) -> Optional[str]:
    if response is not None:
        body = getattr(response, "text", None)
        if isinstance(body, str) and body.strip():
            return body
        if payload is None:
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = None
    if payload is not None:
        try:
            return json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(payload)
    return None


def _print_cloudflare_error(response, fallback_message: Optional[str] = None, payload=None) -> None:
    status = getattr(response, "status_code", None) if response is not None else None
    body = _cloudflare_error_body(response, payload)
    detail = body or fallback_message or "Cloudflare returned no error response."
    if status is None:
        print(
            f"Cloudflare Workers AI request failed (no HTTP status): {detail}",
            flush=True,
        )
    else:
        print(
            f"Cloudflare Workers AI request failed (HTTP {status}): {detail}",
            flush=True,
        )


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = (
        ("arialbd.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("arial.ttf", "DejaVuSans.ttf")
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    lines = []
    current = ""
    for word in text.split():
        pieces = []
        piece = ""
        for character in word:
            candidate_piece = piece + character
            if piece and draw.textbbox((0, 0), candidate_piece, font=font)[2] > max_width:
                pieces.append(piece)
                piece = character
            else:
                piece = candidate_piece
        if piece:
            pieces.append(piece)
        for piece in pieces:
            candidate = f"{current} {piece}".strip()
            if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
                lines.append(current)
                current = piece
            else:
                current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _draw_local_background(
    panel_index: int, headline: str, summary: str
) -> Image.Image:
    image = Image.new("RGB", PANEL_SIZE, "#7BC8F6")
    draw = ImageDraw.Draw(image)
    ink = COLORS["ink"]
    draw.ellipse((475, 26, 550, 101), fill="#F9D95C")
    draw.rectangle((0, 330, PANEL_SIZE[0], PANEL_SIZE[1]), fill="#F9D95C")
    draw.line((0, 330, PANEL_SIZE[0], 330), fill=ink, width=4)
    buildings = ((350, 145, 430, 330), (438, 190, 510, 330), (520, 125, 590, 330))
    for left, top, right, bottom in buildings:
        draw.rectangle((left, top, right, bottom), fill="#9DD8EC", outline=ink, width=3)
        for window_y in range(top + 20, bottom - 20, 32):
            draw.rectangle(
                (left + 14, window_y, left + 27, window_y + 12),
                fill="#FFF9E9",
                outline=ink,
                width=1,
            )
            draw.rectangle(
                (left + 47, window_y, left + 60, window_y + 12),
                fill="#FFF9E9",
                outline=ink,
                width=1,
            )

    topic = _topic_scene(f"{headline} {summary}")
    prop_left, prop_top = 458, 260
    if topic == "weather":
        draw.ellipse((prop_left, prop_top, prop_left + 60, prop_top + 38), fill="white", outline=ink, width=3)
        draw.ellipse((prop_left + 25, prop_top - 16, prop_left + 82, prop_top + 38), fill="white", outline=ink, width=3)
        for x in (prop_left + 20, prop_left + 50, prop_left + 76):
            draw.line((x, prop_top + 46, x - 5, prop_top + 61), fill="#287FC1", width=4)
    elif topic == "sports":
        draw.ellipse((prop_left + 12, prop_top, prop_left + 72, prop_top + 60), fill="#F18B55", outline=ink, width=4)
        draw.arc((prop_left + 22, prop_top + 8, prop_left + 62, prop_top + 52), 30, 150, fill=ink, width=3)
    elif topic == "money":
        for offset in (0, 15, 30):
            draw.ellipse((prop_left + offset, prop_top + 24, prop_left + offset + 48, prop_top + 48), fill="#F9D95C", outline=ink, width=3)
    elif topic == "health":
        draw.rounded_rectangle((prop_left + 8, prop_top, prop_left + 78, prop_top + 62), radius=8, fill="white", outline=ink, width=4)
        draw.rectangle((prop_left + 36, prop_top + 12, prop_left + 50, prop_top + 50), fill="#E84B4B")
        draw.rectangle((prop_left + 24, prop_top + 24, prop_left + 62, prop_top + 38), fill="#E84B4B")
    elif topic == "school":
        for offset, color in ((0, "#E84B4B"), (13, "#F9D95C"), (26, "#63B987")):
            draw.rectangle((prop_left + 6, prop_top + offset, prop_left + 78, prop_top + offset + 14), fill=color, outline=ink, width=2)
    elif topic == "transport":
        draw.rounded_rectangle((prop_left, prop_top + 5, prop_left + 92, prop_top + 56), radius=10, fill="#F9D95C", outline=ink, width=4)
        for x in (prop_left + 16, prop_left + 51):
            draw.rectangle((x, prop_top + 14, x + 24, prop_top + 32), fill="white", outline=ink, width=2)
        for x in (prop_left + 21, prop_left + 70):
            draw.ellipse((x - 8, prop_top + 48, x + 8, prop_top + 64), fill=ink)
    elif topic == "warning":
        draw.polygon(((prop_left + 42, prop_top - 2), (prop_left + 84, prop_top + 64), (prop_left, prop_top + 64)), fill="#F9D95C", outline=ink)
        draw.line((prop_left + 42, prop_top + 18, prop_left + 42, prop_top + 42), fill=ink, width=5)
        draw.ellipse((prop_left + 39, prop_top + 48, prop_left + 45, prop_top + 54), fill=ink)
    else:
        draw.rectangle((prop_left + 5, prop_top + 4, prop_left + 62, prop_top + 66), fill="#FFF9E9", outline=ink, width=4)
        draw.ellipse((prop_left + 57, prop_top + 32, prop_left + 91, prop_top + 66), outline=ink, width=5)
        draw.line((prop_left + 83, prop_top + 60, prop_left + 99, prop_top + 78), fill=ink, width=6)
    return image


def _draw_local_robot() -> Image.Image:
    image = Image.new("RGBA", (380, 420), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    ink = "#111111"
    silver = "#B8C2CA"
    cream = "#FFF2D6"
    draw.ellipse((94, 376, 174, 414), fill=silver, outline=ink, width=5)
    draw.ellipse((208, 376, 288, 414), fill=silver, outline=ink, width=5)
    draw.line((76, 268, 38, 315), fill=silver, width=24)
    draw.line((304, 268, 342, 315), fill=silver, width=24)
    draw.ellipse((22, 300, 58, 336), fill=silver, outline=ink, width=4)
    draw.ellipse((322, 300, 358, 336), fill=silver, outline=ink, width=4)
    draw.ellipse((64, 102, 316, 386), fill=silver, outline=ink, width=7)
    draw.ellipse((87, 130, 293, 302), fill=cream, outline=ink, width=4)
    draw.ellipse((112, 184, 164, 238), fill="white", outline=ink, width=4)
    draw.ellipse((216, 184, 268, 238), fill="white", outline=ink, width=4)
    draw.ellipse((130, 203, 150, 225), fill=ink)
    draw.ellipse((232, 203, 252, 225), fill=ink)
    draw.ellipse((181, 258, 199, 278), fill=ink)
    draw.rounded_rectangle((158, 318, 222, 351), radius=7, fill="#51A875", outline=ink, width=4)
    draw.rounded_rectangle((119, 43, 261, 117), radius=14, fill="#F9D95C", outline=ink, width=6)
    draw.polygon(((84, 108), (296, 108), (314, 128), (66, 128)), fill="#F9D95C", outline=ink)
    for x in (60, 320):
        draw.ellipse((x - 25, 197, x + 25, 247), fill="#E84B4B", outline=ink, width=5)
    return image


def _draw_speech_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
) -> None:
    left, top = 318, 18
    right, bottom = PANEL_SIZE[0] - 18, 120
    tail_start = (left + 30, bottom - 5)
    tail_end = (left + 82, bottom - 5)
    tail_tip = (MASCOT_MOUTH[0] + 35, MASCOT_MOUTH[1] - 30)
    draw.polygon((tail_start, tail_tip, tail_end), fill="white")
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=32,
        fill="white",
        outline="#111111",
        width=3,
    )
    draw.line((tail_start, tail_tip), fill="#111111", width=3)
    draw.line((tail_tip, tail_end), fill="#111111", width=3)
    inner_width = right - left - 28
    inner_height = bottom - top - 20
    font = _font(21, bold=True)
    line_height = 25
    lines = _wrap_text(draw, text, font, inner_width)
    while len(lines) * line_height > inner_height and line_height > 16:
        line_height -= 1
        font = _font(line_height - 4, bold=True)
        lines = _wrap_text(draw, text, font, inner_width)
    text_height = len(lines) * line_height
    y = top + (bottom - top - text_height) // 2
    for line in lines:
        bounds = draw.textbbox((0, 0), line, font=font)
        x = left + (right - left - (bounds[2] - bounds[0])) // 2
        draw.text((x, y), line, fill=COLORS["ink"], font=font)
        y += line_height


def _draw_caption(
    draw: ImageDraw.ImageDraw, panel_x: int, panel_y: int, caption: str
) -> None:
    caption = caption.upper()
    font = _font(18, bold=True)
    bounds = draw.textbbox((0, 0), caption, font=font)
    width = bounds[2] - bounds[0]
    left = panel_x + PANEL_SIZE[0] - width - 12
    top = panel_y + PANEL_SIZE[1] - (bounds[3] - bounds[1]) - 10
    draw.text(
        (left, top),
        caption,
        fill=COLORS["ink"],
        font=font,
        stroke_width=2,
        stroke_fill="white",
    )


def _compose(
    backgrounds: list[Image.Image],
    mascots: list[Image.Image],
    panels: list[Panel],
    banner_title: str,
    source_url: str,
) -> Image.Image:
    canvas = Image.new("RGB", CANVAS_SIZE, COLORS["cream"])
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, CANVAS_SIZE[0], HEADER_HEIGHT), fill=COLORS["ink"])
    draw.text((MARGIN, 22), "PANELPULSE | AI-ASSISTED", fill="white", font=_font(23, True))
    parsed_url = urlparse(source_url.strip())
    source = parsed_url.netloc or "TIMES OF INDIA"
    source_font = _font(20, True)
    source_text = f"SOURCE: {source}"
    source_width = draw.textbbox((0, 0), source_text, font=source_font)[2]
    draw.text(
        (CANVAS_SIZE[0] - MARGIN - source_width, 25),
        source_text,
        fill="white",
        font=source_font,
    )

    for index, background in enumerate(backgrounds):
        x = MARGIN + (index % 2) * (PANEL_SIZE[0] + GUTTER)
        y = HEADER_HEIGHT + MARGIN + (index // 2) * (PANEL_SIZE[1] + GUTTER)
        panel = ImageOps.fit(
            background.convert("RGB"),
            PANEL_SIZE,
            method=Image.Resampling.LANCZOS,
        ).convert("RGBA")
        mascot = ImageOps.contain(
            mascots[index].convert("RGBA"),
            MASCOT_SIZE,
            method=Image.Resampling.LANCZOS,
        )
        mascot_position = (12, PANEL_SIZE[1] - mascot.height - 6)
        panel.alpha_composite(mascot, mascot_position)
        panel_draw = ImageDraw.Draw(panel)
        _draw_speech_bubble(panel_draw, panels[index].dialogue)
        if panels[index].caption:
            _draw_caption(panel_draw, 0, 0, panels[index].caption)
        canvas.paste(panel.convert("RGB"), (x, y))
        draw.rectangle(
            (x, y, x + PANEL_SIZE[0] - 1, y + PANEL_SIZE[1] - 1),
            outline=COLORS["ink"],
            width=6,
        )

    banner = banner_title.upper()
    font_size = 23
    banner_font = _font(font_size, True)
    while draw.textbbox((0, 0), banner, font=banner_font)[2] > 728 and font_size > 12:
        font_size -= 1
        banner_font = _font(font_size, True)
    banner_width = draw.textbbox((0, 0), banner, font=banner_font)[2] + 52
    banner_top = HEADER_HEIGHT + MARGIN + PANEL_SIZE[1] + GUTTER // 2 - 25
    left = (CANVAS_SIZE[0] - banner_width) // 2
    draw.rounded_rectangle(
        (left, banner_top, left + banner_width, banner_top + 50),
        radius=22,
        fill="white",
        outline=COLORS["ink"],
        width=4,
    )
    bounds = draw.textbbox((0, 0), banner, font=banner_font)
    draw.text(
        ((CANVAS_SIZE[0] - (bounds[2] - bounds[0])) // 2, banner_top + 12),
        banner,
        fill=COLORS["ink"],
        font=banner_font,
    )
    return canvas


def generate_cf_comic(
    story_id: str,
    headline: str,
    summary: str = "",
    source_url: str = "",
    cache_dir: str | Path = CACHE_DIR,
    scene_art_dir: str | Path = SCENE_ART_DIR,
) -> ComicResult:
    """Public convenience function; existing comic generators remain unchanged."""
    return CloudflareComicGenerator(cache_dir, scene_art_dir).generate(
        story_id, headline, summary, source_url
    )


def run_live_preview() -> int:
    generator = CloudflareComicGenerator()
    missing = [
        name
        for name, value in (
            ("CLOUDFLARE_ACCOUNT_ID", generator.account_id),
            ("CLOUDFLARE_API_TOKEN", generator.api_token),
        )
        if not value
    ]
    if missing:
        print(
            "Live generation unavailable; add these settings to the repo-root .env: "
            + ", ".join(missing),
            file=sys.stderr,
        )
        return 2

    result = generator.generate(
        "live-preview-battery-story",
        "New battery design could speed up electric car charging",
        (
            "Researchers tested a new battery design in a laboratory. "
            "The prototype reached an 80 percent charge in 12 minutes. "
            "Further testing is planned before commercial use."
        ),
    )
    if not result.used_image_provider:
        print(
            "No new Cloudflare image was generated; see the HTTP status and "
            "response above.",
            file=sys.stderr,
        )
        return 1
    output_path = ROOT / "live_cf_preview.png"
    result.image.save(output_path)
    print(f"Saved Cloudflare comic preview to {output_path}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Generate a real Cloudflare preview")
    arguments = parser.parse_args()
    if arguments.live:
        raise SystemExit(run_live_preview())
    print("Run test_cf_comic.py for offline tests, or add --live for Cloudflare generation.")
