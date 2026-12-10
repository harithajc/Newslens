"""Generate vibrant, bubbly 4-panel news comics using your real robot mascot + parallel FLUX scenes."""
from __future__ import annotations

import argparse
import base64
import binascii
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import urlparse

from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
import requests


ROOT = Path(__file__).resolve().parent
SCENE_ART_DIR = ROOT / "scene_art"
CACHE_DIR = ROOT / "cache"
API_URL = (
    "https://api.cloudflare.com/client/v4/accounts/"
    "{account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
)

PANEL_SIZE = (620, 440)
MARGIN = 22
GUTTER = 16
HEADER_HEIGHT = 72
CANVAS_SIZE = (
    MARGIN * 2 + PANEL_SIZE[0] * 2 + GUTTER,
    MARGIN * 2 + PANEL_SIZE[1] * 2 + GUTTER + HEADER_HEIGHT,
)
BACKGROUND_SLOTS = (0, 1, 2, 3)

# Your original robot cutout settings
MASCOT_CROP_RIGHT = 0.52
MASCOT_SIZE = (300, 365)
MASCOT_MOUTH = (228, 192)

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
KNOWN_MASCOT_NAMES = {
    "checkmark",
    "closing_calm",
    "health",
    "law",
    "magnifier",
    "money",
    "newspaper",
    "newspaper_calm",
    "school",
    "sports",
    "transport",
    "warning",
    "weather",
}

TOPIC_SCENES = {
    "health": (
        "health",
        ("health", "hospital", "doctor", "vaccine", "patient", "medical", "fitness", "psychology", "mental"),
        "a glowing turquoise wellness monitor, colorful heart-and-mind icons, and medical kit",
    ),
    "weather": (
        "weather",
        ("rain", "flood", "storm", "weather", "monsoon", "heat", "climate"),
        "a bright red umbrella, fluffy clouds, golden sun, and colorful weather radar screen",
    ),
    "school": (
        "school",
        ("school", "college", "student", "university", "exam", "education", "study", "children", "parents"),
        "vibrant stacked textbooks, a sleek laptop, and a golden graduation cap",
    ),
    "law": (
        "law",
        ("court", "judge", "verdict", "ruling", "law", "legal", "supreme", "property", "road", "rights"),
        "gleaming golden scales of justice beside colorful suburban houses and a tree-lined street",
    ),
    "sports": (
        "sports",
        ("cricket", "match", "tournament", "goal", "medal", "olympic", "stadium", "game"),
        "a gleaming golden championship trophy, confetti, and a vibrant stadium scoreboard",
    ),
    "battery": (
        "battery",
        ("battery", "charging", "electric car", "electric vehicle", "ev", "tech", "ai", "phone", "apple", "microsoft"),
        "a giant glowing cobalt-blue futuristic smartphone, holographic spark icons, and colorful tech chips",
    ),
    "money": (
        "money",
        ("price", "rupee", "inflation", "economy", "tax", "debt", "market", "bank", "rbi", "budget"),
        "a glossy pink piggy bank, stacked shiny gold coins, and a bright emerald rising arrow chart",
    ),
    "transport": (
        "transport",
        ("flight", "train", "metro", "airport", "traffic", "highway", "rail"),
        "a sleek bright-red-and-blue modern metro train and colorful city map pin",
    ),
    "warning": (
        "warning",
        ("accident", "crash", "fire", "blast", "earthquake", "alert", "safety"),
        "an illuminated colorful city map board and bright golden safety shield",
    ),
}

COLORS = {
    "ink": "#18202A",
    "cream": "#FFFDF6",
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
    """Render a vibrant 4-panel comic with your real robot mascot + parallel FLUX scenes."""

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
        force_refresh: bool = False,
    ) -> ComicResult:
        if not story_id.strip():
            raise ValueError("story_id must not be empty")
        clean_headline = _clean_text(headline)
        if not clean_headline:
            raise ValueError("headline must not be empty")

        clean_summary = _clean_text(summary)
        story_key = hashlib.sha256(
            f"my-robot-vibrant-v8:{story_id}".encode("utf-8")
        ).hexdigest()

        panels = _build_panels(clean_headline, clean_summary)
        generated_copy = None
        if not force_refresh:
            generated_copy = self._cached_story_copy(
                story_key,
                clean_headline,
                clean_summary,
            )
        if generated_copy is None:
            generated_copy = _generate_story_copy(
                clean_headline,
                clean_summary,
                self.account_id,
                self.api_token,
            )
            if generated_copy is not None:
                self._save_story_copy(story_key, generated_copy)

        generated_banner = None
        if generated_copy is not None:
            dialogues, scene_prompts, captions, generated_banner = generated_copy
            panels = [
                Panel(
                    dialogue=dialogues[index],
                    prompt=scene_prompts[index] if scene_prompts[index] else panel.prompt,
                    caption=captions.get(index, panel.caption),
                )
                for index, panel in enumerate(panels)
            ]

        banner_title = generated_banner or _banner_title(clean_headline)
        mascots = self._load_mascot_cutouts(
            force_refresh=force_refresh,
            headline=clean_headline,
            summary=clean_summary,
        )

        def _fetch_panel(index_and_panel: tuple[int, Panel]) -> tuple[Image.Image, bool]:
            index, panel = index_and_panel
            slot = BACKGROUND_SLOTS[index]
            background = None if force_refresh else self._cached_image(story_key, slot)
            if background is not None:
                return background, False
            background = self._cloudflare_image(panel.prompt)
            if background is not None:
                self._save_cached_image(story_key, slot, background)
                return background, True
            return _draw_vibrant_fallback_panel(index), False

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_fetch_panel, enumerate(panels)))

        backgrounds = [img for img, _ in results]
        used_provider = any(used for _, used in results)

        return ComicResult(
            image=_compose_bubbly_comic(
                backgrounds,
                mascots,
                panels,
                banner_title,
                source_url,
            ),
            used_image_provider=used_provider,
            panels=tuple(panels),
            banner_title=banner_title,
        )

    def _cached_image(self, story_key: str, panel_index: int) -> Optional[Image.Image]:
        path = self._background_cache_path(story_key, panel_index)
        if not path.is_file():
            return None
        try:
            with Image.open(path) as cached:
                return cached.convert("RGB")
        except OSError:
            return None

    def _cloudflare_image(self, prompt: str) -> Optional[Image.Image]:
        if not self.account_id or not self.api_token:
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
                return generated.convert("RGB")
        except requests.RequestException as error:
            _print_cloudflare_error(error.response or response, fallback_message=str(error))
            return None
        except (ValueError, KeyError, TypeError, binascii.Error, OSError) as error:
            _print_cloudflare_error(
                response,
                fallback_message=f"Invalid Cloudflare image response: {error}",
            )
            return None

    def _save_cached_image(self, story_key: str, panel_index: int, image: Image.Image) -> None:
        path = self._background_cache_path(story_key, panel_index)
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, format="PNG")

    def _background_cache_path(self, story_key: str, panel_index: int) -> Path:
        folder = self.cache_dir / story_key / "panels"
        return folder / f"panel_{panel_index}.png"

    def _cached_story_copy(
        self, story_key: str, headline: str, summary: str
    ) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str]]]:
        path = self.cache_dir / story_key / "story_copy.json"
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return _normalize_story_copy(payload, headline, summary)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save_story_copy(
        self,
        story_key: str,
        story_copy: tuple[list[str], list[str], dict[int, str], Optional[str]],
    ) -> None:
        panels, scenes, captions, banner = story_copy
        folder = self.cache_dir / story_key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "story_copy.json").write_text(
            json.dumps(
                {
                    "panels": panels,
                    "scenes": scenes,
                    "banner": banner,
                    "captions": [captions.get(1, ""), captions.get(3, "")],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def _load_mascot_cutouts(
        self,
        force_refresh: bool = False,
        headline: str = "",
        summary: str = "",
    ) -> list[Image.Image]:
        cutout_dir = self.cache_dir / "mascot_cutouts"
        source_paths = _mascot_source_paths(self.scene_art_dir, headline, summary)
        cutouts = []
        for panel_index in range(4):
            source_path = source_paths[panel_index % len(source_paths)]
            relative_path = source_path.relative_to(self.scene_art_dir).as_posix()
            cache_identity = relative_path
            if source_path.stem.casefold() == "magnifier":
                cache_identity += "|lens-fill-e3f6ff-v1"
            source_key = hashlib.sha256(cache_identity.encode("utf-8")).hexdigest()[:12]
            cache_path = cutout_dir / f"{source_path.stem}_{source_key}_artwork_clean.png"
            cutout = None
            if cache_path.is_file() and not force_refresh:
                try:
                    with Image.open(cache_path) as cached:
                        cutout = cached.convert("RGBA")
                except OSError:
                    cutout = None
            if cutout is None or cutout.getchannel("A").getbbox() is None:
                cutout = _extract_mascot_cutout(source_path)
                cutout_dir.mkdir(parents=True, exist_ok=True)
                cutout.save(cache_path, format="PNG")
            cutouts.append(cutout)
        return cutouts


# ---- Your Actual Robot Mascot Loader ----
def _discover_mascot_poses(scene_art_dir: Path) -> list[Path]:
    if not scene_art_dir.is_dir():
        return []
    files = sorted(
        (path for path in scene_art_dir.rglob("*") if path.is_file()),
        key=lambda path: path.as_posix().casefold(),
    )
    mascot_poses = []
    for path in files:
        if path.suffix.casefold() not in IMAGE_EXTENSIONS:
            continue
        relative = path.relative_to(scene_art_dir)
        parts = tuple(part.casefold() for part in relative.parts)
        stem = path.stem.casefold()
        is_mascot = (
            stem in KNOWN_MASCOT_NAMES
            or stem.startswith("pose_")
            or len(parts) == 1
            or any(
                marker in part
                for part in parts[:-1]
                for marker in ("robot", "mascot", "character", "pose")
            )
            or any(marker in stem for marker in ("robot", "mascot", "pose"))
        )
        if is_mascot:
            mascot_poses.append(path)
    return mascot_poses


def _mascot_source_paths(
    scene_art_dir: Path, headline: str = "", summary: str = ""
) -> list[Path]:
    pose_paths = _discover_mascot_poses(scene_art_dir)
    if not pose_paths:
        raise FileNotFoundError(f"No robot mascot artwork found under {scene_art_dir}")

    named_poses = {path.stem.casefold(): path for path in pose_paths}
    if any(path.stem.casefold().startswith("pose_") for path in pose_paths):
        generic_poses = sorted(
            (p for p in pose_paths if p.stem.casefold().startswith("pose_")),
            key=lambda p: p.as_posix().casefold(),
        )
        return [generic_poses[index % len(generic_poses)] for index in range(4)]

    topic = _topic_info(f"{headline} {summary}")[0]
    panel_three_prefs = (
        (topic, "checkmark", "health") if topic != "magnifier" else ("checkmark", "health")
    )
    panel_preferences = (
        ("newspaper",),
        ("magnifier",),
        panel_three_prefs,
        ("closing_calm",),
    )
    selected = []
    for panel_index, preferred_names in enumerate(panel_preferences):
        source = next(
            (
                named_poses[name]
                for name in preferred_names
                if name in named_poses and named_poses[name] not in selected
            ),
            None,
        )
        if source is None:
            later_names = {
                name
                for later_prefs in panel_preferences[panel_index + 1 :]
                for name in later_prefs
            }
            source = next(
                (
                    p for p in pose_paths
                    if p not in selected and p.stem.casefold() not in later_names
                ),
                None,
            )
        if source is None:
            source = next(
                (p for p in pose_paths if p not in selected),
                pose_paths[len(selected) % len(pose_paths)],
            )
        selected.append(source)
    return selected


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


def _fill_magnifier_lens(image: Image.Image) -> None:
    width, height = image.size
    lens_box = (
        round(width * 0.4304),
        round(height * 0.3479),
        round(width * 0.535),
        round(height * 0.553),
    )
    ImageDraw.Draw(image).ellipse(lens_box, fill="#E3F6FF")


def _extract_mascot_cutout(source_path: Path) -> Image.Image:
    with Image.open(source_path) as source:
        image_source = source.convert("RGB")
        is_magnifier = source_path.stem.casefold() == "magnifier"
        if is_magnifier:
            _fill_magnifier_lens(image_source)
        crop_right = 0.58 if is_magnifier else MASCOT_CROP_RIGHT
        right = int(source.width * crop_right)
        cropped = image_source.crop((0, 0, right, source.height))
        image = _remove_corner_background(cropped)
    alpha = image.getchannel("A")
    alpha = alpha.filter(ImageFilter.MinFilter(3)).filter(
        ImageFilter.GaussianBlur(radius=0.4)
    )
    image.putalpha(alpha)
    bounds = image.getchannel("A").getbbox()
    if bounds is None:
        raise ValueError(f"No mascot artwork remains after cropping {source_path}")
    return image.crop(bounds)


# ---- Vibrant Story Scene Prompts (NO robots in FLUX, rich saturated colors) ----
def _clean_text(value: str) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]*>", " ", text)
    return " ".join(text.split())


def _topic_info(text: str) -> tuple[str, str]:
    lowered = text.casefold()
    best_name = "magnifier"
    best_prop = "a colorful glowing news tablet, floating charts, and bright sparkle icons"
    best_score = 0
    for name, words, prop in TOPIC_SCENES.values():
        score = sum(
            len(re.findall(r"\b" + re.escape(word) + r"s?\b", lowered))
            for word in words
        )
        if score > best_score:
            best_name, best_prop, best_score = name, prop, score
    return best_name, best_prop


def _wrap_vibrant_scene_prompt(prop_description: str, panel_index: int) -> str:
    if panel_index == 0:
        setting = (
            f"vibrant colorful sunny cartoon city street with coral-pink and teal buildings, lush green trees, "
            f"bright azure blue sky, golden sidewalk, and {prop_description} prominently featured on the lower-right side"
        )
    elif panel_index == 1:
        setting = (
            f"rich bright turquoise and sky-blue radial sunburst cartoon studio background with playful floating clouds "
            f"and a large bold colorful cartoon illustration of {prop_description} on the lower-right side"
        )
    elif panel_index == 2:
        setting = (
            f"warm rich golden-yellow and tangerine sunburst cartoon studio background with a cheerful cartoon college student "
            f"in a bright teal hoodie standing in the lower-right pointing happily at {prop_description}"
        )
    else:
        setting = (
            "lively vibrant sunny cartoon neighborhood plaza with warm orange shop awnings, bright blue sky, green trees, "
            "and a cheerful diverse group of smiling young students waving together in the lower-right background"
        )

    return (
        "Vibrant colorful 2D cartoon webcomic illustration, rich saturated colors, bold clean black ink outlines, "
        "cheerful Pixar-inspired cel-shaded palette, bright daylight, "
        "left foreground kept clear and open, NO robots, NO androids, NO speech bubbles, "
        "NO text, NO words, NO letters, NO numbers, NO watermarks; "
        + setting
    )


def _split_sentences(text: str) -> list[str]:
    return [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", _clean_text(text))
        if len(s.strip()) > 6
    ]


def _clamp_complete_sentence(text: str, max_words: int = 12) -> str:
    cleaned = _clean_text(text).rstrip(".!?")
    words = cleaned.split()
    if len(words) > max_words:
        # Prefer cutting at a natural clause boundary if one fits
        clauses = re.split(
            r"[,;:]\s+|\s+(?:which|while|where|because)\s+",
            cleaned,
            flags=re.IGNORECASE,
        )
        if clauses and 4 <= len(clauses[0].split()) <= max_words:
            words = clauses[0].strip().split()
        else:
            words = words[:max_words]
    trailing_stop = {
        "a", "an", "the", "to", "of", "in", "on", "for", "with", "without", "at", "by",
        "from", "into", "over", "under", "about", "against", "through", "between",
        "and", "or", "but", "that", "which", "who", "whom", "whose", "where", "when",
        "while", "because", "their", "its", "is", "are", "was", "were",
        "be", "been", "being", "not", "should", "could", "would", "will", "can",
    }
    while len(words) > 4 and words[-1].strip(".,;:!?").casefold() in trailing_stop:
        words.pop()
    result = " ".join(words).rstrip(".,;:!?")
    return (result + ".") if result else "Here is the latest update."


def _build_panels(headline: str, summary: str) -> list[Panel]:
    sentences = [
        s for s in _split_sentences(summary)
        if s.casefold().rstrip(".!") != headline.casefold().rstrip(".!")
    ]
    hook = _clamp_complete_sentence(headline, max_words=11)
    core_fact = _clamp_complete_sentence(
        sentences[0] if sentences else headline,
        max_words=12,
    )
    impact_source = sentences[1] if len(sentences) > 1 else (sentences[0] if sentences else headline)
    key_impact = _clamp_complete_sentence(impact_source, max_words=12)
    closer_bubble = "Stay tuned as this big story unfolds!"
    footer_question = _clean_closing_question(headline)

    story_lines = (hook, core_fact, key_impact, closer_bubble)
    _, prop_desc = _topic_info(f"{headline} {summary}")
    panel_two_footer = "KEY FACT FROM THE STORY."

    return [
        Panel(
            dialogue=story_lines[index],
            prompt=_wrap_vibrant_scene_prompt(prop_desc, index),
            caption=(
                panel_two_footer
                if index == 1
                else (footer_question if index == 3 else None)
            ),
        )
        for index in range(4)
    ]


def _clean_closing_question(headline: str) -> str:
    lowered = headline.casefold()

    def has_word(*words: str) -> bool:
        return any(re.search(r"\b" + re.escape(w) + r"\b", lowered) for w in words)

    if has_word("court", "judge", "ruling", "verdict", "road", "property", "law"):
        return "HOW WOULD THIS RULING AFFECT YOU?"
    if has_word("ai", "tech", "phone", "apple", "google", "microsoft", "app", "gadget"):
        return "SHOULD AI HAVE STRICTER LIMITS?"
    if has_word("price", "tax", "rupee", "economy", "bank", "market", "cost"):
        return "HOW WILL THIS IMPACT YOUR WALLET?"
    if has_word("student", "exam", "college", "school", "university"):
        return "WHAT DO STUDENTS THINK ABOUT THIS?"
    if has_word("children", "parents", "family", "psychology", "kids", "mental"):
        return "DO YOU AGREE WITH THIS ADVICE?"
    if has_word("cricket", "match", "olympic", "medal", "tournament"):
        return "CAN THEY KEEP THIS MOMENTUM GOING?"
    return "WHAT DO YOU THINK ABOUT THIS?"


def _generate_story_copy(
    headline: str,
    summary: str,
    account_id: Optional[str],
    api_token: Optional[str],
) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str]]]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key and not (account_id and api_token):
        return None

    prompt = (
        "Write a fun, super crisp 4-panel webcomic script for college students and young readers.\n"
        "STRICT LENGTH RULE: Every panel dialogue MUST be a COMPLETE sentence of 6 to 11 words only.\n"
        "- Panel 1: Catchy conversational hook (6-10 words).\n"
        "- Panel 2: Main fact in plain everyday words (6-11 words).\n"
        "- Panel 3: Why it matters or key impact (6-11 words).\n"
        "- Panel 4: Upbeat closing note (6-10 words, NOT a question).\n"
        "Also return:\n"
        "- 'scenes': 4 short colorful cartoon object/prop descriptions (5-12 words each, NO robots) "
        "to show on the right side of each panel (e.g. 'giant glowing blue AI safety shield and warning sign').\n"
        "- 'captions': 2 short uppercase bottom-right footer lines (3-5 words each): "
        "[Panel 2 short milestone/fact that does NOT repeat Panel 2's opening words, Panel 4 fun reader question].\n"
        "- 'banner': A punchy 4-6 word pill title like 'TECH IN 4 PANELS: AI SAFETY WARNING!'.\n"
        "Return raw JSON only with keys: panels, scenes, captions, banner.\n"
        f"Title: {headline}\nSummary: {summary}"
    )

    if api_key:
        try:
            response = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/models/"
                "gemini-2.5-flash:generateContent",
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=30,
            )
            response.raise_for_status()
            raw_response = response.json()["candidates"][0]["content"]["parts"][0]["text"]
            parsed = _normalize_story_copy(_parse_story_json(raw_response), headline, summary)
            if parsed is not None:
                return parsed
        except Exception as error:
            print(f"Gemini copy failed, trying Cloudflare Llama: {error}", flush=True)

    if account_id and api_token:
        try:
            response = requests.post(
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{account_id}/ai/run/@cf/meta/llama-3.1-8b-instruct-fp8-fast",
                headers={"Authorization": f"Bearer {api_token}"},
                json={
                    "messages": [
                        {"role": "system", "content": "Return only valid JSON."},
                        {"role": "user", "content": prompt},
                    ]
                },
                timeout=30,
            )
            response.raise_for_status()
            raw_response = response.json()["result"].get("response")
            return _normalize_story_copy(_parse_story_json(raw_response), headline, summary)
        except Exception as error:
            print(f"Cloudflare Llama copy failed: {error}", flush=True)

    return None


def _parse_story_json(raw_response) -> dict:
    if isinstance(raw_response, dict):
        return raw_response
    if not isinstance(raw_response, str):
        raise TypeError("Story copy response must be JSON")
    cleaned = re.sub(r"```(?:\s*json)?", "", raw_response, flags=re.IGNORECASE).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        return json.loads(cleaned[start : end + 1])
    raise ValueError("No valid JSON object found")


def _normalize_story_copy(
    payload: dict, headline: str, summary: str
) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str]]]:
    if not isinstance(payload, dict):
        return None
    raw_panels = payload.get("panels")
    if (
        not isinstance(raw_panels, list)
        or len(raw_panels) != 4
        or any(not isinstance(item, str) or not item.strip() for item in raw_panels)
    ):
        return None

    panels = [_clamp_complete_sentence(item, max_words=13) for item in raw_panels]

    raw_scenes = payload.get("scenes")
    scenes: list[str] = []
    for idx in range(4):
        if (
            isinstance(raw_scenes, list)
            and len(raw_scenes) > idx
            and isinstance(raw_scenes[idx], str)
            and len(raw_scenes[idx].strip()) > 5
        ):
            scenes.append(_wrap_vibrant_scene_prompt(_clean_text(raw_scenes[idx]), idx))
        else:
            scenes.append("")

    raw_captions = payload.get("captions")
    captions: dict[int, str] = {}
    if isinstance(raw_captions, list) and len(raw_captions) >= 1 and isinstance(raw_captions[0], str):
        c1 = _clean_text(raw_captions[0]).upper()
        captions[1] = c1 if not panels[1].upper().startswith(c1[:12]) else "KEY FACT FROM THE STORY."
    else:
        captions[1] = "KEY FACT FROM THE STORY."

    if isinstance(raw_captions, list) and len(raw_captions) >= 2 and isinstance(raw_captions[1], str):
        q = _clean_text(raw_captions[1]).upper()
        captions[3] = q if q != panels[3].upper() else _clean_closing_question(headline)
    else:
        captions[3] = _clean_closing_question(headline)

    raw_banner = payload.get("banner")
    banner = (
        _clean_text(raw_banner)
        if isinstance(raw_banner, str) and 2 <= len(raw_banner.split()) <= 8
        else _banner_title(headline)
    )
    return panels, scenes, captions, banner


def _banner_title(headline: str) -> str:
    stop = {"a", "an", "the", "of", "in", "on", "to", "for", "says", "said"}
    words = [
        w.strip(".,:;!?()[]{}\"'")
        for w in headline.split()
        if w.strip(".,:;!?()[]{}\"'").casefold() not in stop
    ]
    picked = words[:4]
    while len(picked) > 2 and (
        picked[-1].endswith(("'s", "'S", "’s", "’S"))
        or picked[-1].casefold() in {"new", "old", "big", "more", "may", "can", "will"}
    ):
        picked.pop()
    short = " ".join(picked).upper() or "DAILY BRIEFING"
    return f"NEWS IN 4 PANELS: {short}!"


def _print_cloudflare_error(response, fallback_message: Optional[str] = None, payload=None) -> None:
    status = getattr(response, "status_code", None) if response is not None else None
    detail = fallback_message or "Cloudflare returned an error."
    if response is not None and getattr(response, "text", None):
        detail = response.text[:300]
    elif payload is not None:
        detail = str(payload)[:300]
    print(f"Cloudflare Workers AI failed (status={status}): {detail}", flush=True)


def _bubbly_font(size: int, bold: bool = True) -> ImageFont.ImageFont:
    names = (
        ("comicbd.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("comic.ttf", "segoeui.ttf", "arial.ttf", "DejaVuSans.ttf")
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> list[str]:
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _draw_vibrant_fallback_panel(panel_index: int) -> Image.Image:
    bg_colors = ("#4FC3F7", "#29B6F6", "#FFD54F", "#4DD0E1")
    img = Image.new("RGB", PANEL_SIZE, bg_colors[panel_index % 4])
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, PANEL_SIZE[1] - 85, PANEL_SIZE[0], PANEL_SIZE[1]), fill="#FFB74D")
    draw.line(
        (0, PANEL_SIZE[1] - 85, PANEL_SIZE[0], PANEL_SIZE[1] - 85),
        fill=COLORS["ink"],
        width=3,
    )
    return img


def _draw_sparkle(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int = 8) -> None:
    points = [
        (cx, cy - size),
        (cx + size // 3, cy - size // 3),
        (cx + size, cy),
        (cx + size // 3, cy + size // 3),
        (cx, cy + size),
        (cx - size // 3, cy + size // 3),
        (cx - size, cy),
        (cx - size // 3, cy - size // 3),
    ]
    draw.polygon(points, fill="#FFE066", outline=COLORS["ink"])


def _draw_bubbly_speech_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    uppercase: bool = False,
) -> None:
    display_text = text.upper() if uppercase else text
    left, top = 272, 14
    right, bottom = PANEL_SIZE[0] - 16, 138

    tail_start = (left + 30, bottom - 6)
    tail_end = (left + 74, bottom - 6)
    tail_tip = (MASCOT_MOUTH[0] + 20, MASCOT_MOUTH[1] - 24)

    draw.polygon((tail_start, tail_tip, tail_end), fill="white")
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=42,
        fill="white",
        outline=COLORS["ink"],
        width=3,
    )
    draw.line((tail_start, tail_tip), fill=COLORS["ink"], width=3)
    draw.line((tail_tip, tail_end), fill=COLORS["ink"], width=3)
    _draw_sparkle(draw, left - 12, top + 18, size=7)

    inner_width = right - left - 34
    inner_height = bottom - top - 22
    font_size = 21 if not uppercase else 18
    font = _bubbly_font(font_size, bold=True)
    line_height = font_size + 5
    lines = _wrap_text(draw, display_text, font, inner_width)

    while (
        len(lines) * line_height > inner_height
        or any(draw.textbbox((0, 0), line, font=font)[2] > inner_width for line in lines)
    ) and font_size > 12:
        font_size -= 1
        line_height = font_size + 5
        font = _bubbly_font(font_size, bold=True)
        lines = _wrap_text(draw, display_text, font, inner_width)

    text_height = len(lines) * line_height
    y = top + (bottom - top - text_height) // 2 - 2
    for line in lines:
        bounds = draw.textbbox((0, 0), line, font=font)
        x = left + (right - left - (bounds[2] - bounds[0])) // 2
        draw.text((x, y), line, fill=COLORS["ink"], font=font)
        y += line_height


def _draw_footer_line(draw: ImageDraw.ImageDraw, caption: str) -> None:
    text = caption.upper()
    font_size = 17
    font = _bubbly_font(font_size, bold=True)
    max_width = PANEL_SIZE[0] - 32
    while draw.textbbox((0, 0), text, font=font)[2] > max_width and font_size > 11:
        font_size -= 1
        font = _bubbly_font(font_size, bold=True)

    bounds = draw.textbbox((0, 0), text, font=font)
    x = PANEL_SIZE[0] - (bounds[2] - bounds[0]) - 16
    y = PANEL_SIZE[1] - (bounds[3] - bounds[1]) - 14
    draw.text(
        (x, y),
        text,
        fill=COLORS["ink"],
        font=font,
        stroke_width=3,
        stroke_fill="white",
    )


def _compose_bubbly_comic(
    backgrounds: list[Image.Image],
    mascots: list[Image.Image],
    panels: list[Panel],
    banner_title: str,
    source_url: str,
) -> Image.Image:
    canvas = Image.new("RGB", CANVAS_SIZE, COLORS["cream"])
    draw = ImageDraw.Draw(canvas)

    draw.rectangle((0, 0, CANVAS_SIZE[0], HEADER_HEIGHT), fill=COLORS["ink"])
    draw.text(
        (MARGIN, 21),
        "PANELPULSE | AI-ASSISTED",
        fill="white",
        font=_bubbly_font(21, bold=True),
    )
    parsed_url = urlparse(source_url.strip())
    source = parsed_url.netloc or "timesofindia.indiatimes.com"
    source_font = _bubbly_font(18, bold=True)
    source_text = f"SOURCE: {source}"
    source_width = draw.textbbox((0, 0), source_text, font=source_font)[2]
    draw.text(
        (CANVAS_SIZE[0] - MARGIN - source_width, 24),
        source_text,
        fill="white",
        font=source_font,
    )

    for index, background in enumerate(backgrounds):
        x = MARGIN + (index % 2) * (PANEL_SIZE[0] + GUTTER)
        y = HEADER_HEIGHT + MARGIN + (index // 2) * (PANEL_SIZE[1] + GUTTER)

        fitted = ImageOps.fit(
            background.convert("RGB"),
            PANEL_SIZE,
            method=Image.Resampling.LANCZOS,
        )
        # Boost background saturation so scenes pop with rich, cheerful color
        vibrant_bg = ImageEnhance.Color(fitted).enhance(1.22).convert("RGBA")

        # Soft ground shadow under your robot
        shadow = Image.new("RGBA", PANEL_SIZE, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).ellipse(
            (46, PANEL_SIZE[1] - 34, 256, PANEL_SIZE[1] - 8),
            fill=(24, 32, 42, 90),
        )
        vibrant_bg.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))

        # Composite your exact robot mascot from scene_art/
        mascot = ImageOps.contain(
            mascots[index].convert("RGBA"),
            MASCOT_SIZE,
            method=Image.Resampling.LANCZOS,
        )
        mascot_pos = (14, PANEL_SIZE[1] - mascot.height - 8)
        vibrant_bg.alpha_composite(mascot, mascot_pos)

        panel_draw = ImageDraw.Draw(vibrant_bg)
        _draw_bubbly_speech_bubble(
            panel_draw,
            panels[index].dialogue,
            uppercase=(index != 0),
        )
        if panels[index].caption:
            _draw_footer_line(panel_draw, panels[index].caption)

        canvas.paste(vibrant_bg.convert("RGB"), (x, y))
        draw.rectangle(
            (x, y, x + PANEL_SIZE[0] - 1, y + PANEL_SIZE[1] - 1),
            outline=COLORS["ink"],
            width=4,
        )

    banner = banner_title.upper()
    font_size = 20
    banner_font = _bubbly_font(font_size, bold=True)
    while draw.textbbox((0, 0), banner, font=banner_font)[2] > 760 and font_size > 12:
        font_size -= 1
        banner_font = _bubbly_font(font_size, bold=True)

    banner_width = draw.textbbox((0, 0), banner, font=banner_font)[2] + 48
    banner_top = HEADER_HEIGHT + MARGIN + PANEL_SIZE[1] + GUTTER // 2 - 23
    left = (CANVAS_SIZE[0] - banner_width) // 2
    draw.rounded_rectangle(
        (left, banner_top, left + banner_width, banner_top + 46),
        radius=23,
        fill="white",
        outline=COLORS["ink"],
        width=3,
    )
    bounds = draw.textbbox((0, 0), banner, font=banner_font)
    draw.text(
        ((CANVAS_SIZE[0] - (bounds[2] - bounds[0])) // 2, banner_top + 10),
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
    force_refresh: bool = False,
) -> ComicResult:
    """Public convenience function used by APP/backend/main.py."""
    return CloudflareComicGenerator(cache_dir, scene_art_dir).generate(
        story_id,
        headline,
        summary,
        source_url,
        force_refresh=force_refresh,
    )