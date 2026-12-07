"""Generate four-panel comics with Cloudflare FLUX and Pillow-rendered text."""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import html
import importlib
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
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parent
SCENE_ART_DIR = ROOT / "scene_art"
CACHE_DIR = ROOT / "cache"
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
MASCOT_CROP_RIGHT = 0.52
BACKGROUND_SLOTS = (0, None, None, 1)
MASCOT_SIZE = (320, 390)
MASCOT_MOUTH = (235, 195)

TOPIC_SCENES = {
    "health": ("health", ("health", "hospital", "doctor", "vaccine", "patient")),
    "weather": ("weather", ("rain", "flood", "storm", "weather", "monsoon")),
    "school": ("school", ("school", "college", "student", "university", "exam")),
    "law": ("law", ("court", "judge", "verdict", "ruling", "law")),
    "sports": ("sports", ("cricket", "match", "tournament", "goal", "medal")),
    "battery": ("battery", ("battery", "charging", "electric car", "electric vehicle", "ev")),
    "money": ("money", ("price", "rupee", "inflation", "economy", "tax", "debt")),
    "transport": ("transport", ("flight", "train", "metro", "airport", "traffic")),
    "warning": ("warning", ("accident", "crash", "fire", "blast", "earthquake")),
}
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
ICON_EXTENSIONS = IMAGE_EXTENSIONS + (".svg",)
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


@dataclass(frozen=True)
class SceneArtAssets:
    mascot_poses: tuple[Path, ...]
    backgrounds: tuple[Path, ...]
    topic_icons: tuple[Path, ...]
    ui_badges: tuple[Path, ...]
    fonts: tuple[Path, ...]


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
        force_refresh: bool = False,
    ) -> ComicResult:
        if not story_id.strip():
            raise ValueError("story_id must not be empty")
        clean_headline = _clean_text(headline)
        if not clean_headline:
            raise ValueError("headline must not be empty")

        clean_summary = _clean_text(summary)
        story_key = hashlib.sha256(story_id.encode("utf-8")).hexdigest()
        panels = _build_panels(clean_headline, clean_summary)
        assets = _discover_scene_art_assets(self.scene_art_dir)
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
            dialogues, captions, generated_banner = generated_copy
            panels = [
                Panel(
                    dialogue=dialogues[index],
                    prompt=panel.prompt,
                    caption=captions.get(index, panel.caption),
                )
                for index, panel in enumerate(panels)
            ]
        banner_title = generated_banner or _banner_title(clean_headline)
        backgrounds = []
        used_provider = False
        mascots = self._load_mascot_cutouts(
            force_refresh=force_refresh,
            headline=clean_headline,
            summary=clean_summary,
            assets=assets,
        )
        scene_images = {}

        for index, panel in enumerate(panels):
            slot = BACKGROUND_SLOTS[index]
            if slot is None:
                backgrounds.append(_draw_studio_background())
                continue
            background = scene_images.get(slot)
            if background is None:
                background = (
                    None if force_refresh else self._cached_image(story_key, slot)
                )
                if background is None:
                    background = self._cloudflare_image(panel.prompt)
                    if background is not None:
                        self._save_cached_image(story_key, slot, background)
                        used_provider = True
                    else:
                        background = _draw_local_background(
                            index,
                            self.scene_art_dir,
                            assets,
                        )
                scene_images[slot] = background
            backgrounds.append(background)

        return ComicResult(
            image=_compose(
                backgrounds,
                mascots,
                panels,
                banner_title,
                source_url,
                clean_headline,
                clean_summary,
                assets,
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
        path = self._background_cache_path(story_key, panel_index)
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, format="PNG")

    def _background_cache_path(self, story_key: str, panel_index: int) -> Path:
        if panel_index not in (0, 1):
            raise ValueError(f"Unknown background slot: {panel_index}")
        folder = self.cache_dir / story_key / "backgrounds"
        return folder / f"scene_{panel_index}.png"

    def _cached_story_copy(
        self, story_key: str, headline: str, summary: str
    ) -> Optional[tuple[list[str], dict[int, str], Optional[str]]]:
        path = self.cache_dir / story_key / "story_copy.json"
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            story_copy = _normalize_story_copy(payload, headline, summary)
            if story_copy is not None:
                return story_copy
            print(f"Ignoring invalid cached story copy: {path}")
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"Could not read cached story copy {path}: {error}")
        return None

    def _save_story_copy(
        self,
        story_key: str,
        story_copy: tuple[list[str], dict[int, str], Optional[str]],
    ) -> None:
        panels, captions, banner = story_copy
        folder = self.cache_dir / story_key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "story_copy.json").write_text(
            json.dumps(
                {
                    "panels": panels,
                    "banner": banner,
                    "captions": [captions[1], captions[3]],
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
        assets: Optional[SceneArtAssets] = None,
    ) -> list[Image.Image]:
        cutout_dir = self.cache_dir / "mascot_cutouts"
        cutouts = []
        assets = assets or _discover_scene_art_assets(self.scene_art_dir)
        source_paths = _mascot_source_paths(
            self.scene_art_dir,
            headline,
            summary,
            assets,
        )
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


def _discover_scene_art_assets(scene_art_dir: Path) -> SceneArtAssets:
    if not scene_art_dir.is_dir():
        return SceneArtAssets((), (), (), (), ())

    files = sorted(
        (path for path in scene_art_dir.rglob("*") if path.is_file()),
        key=lambda path: path.as_posix().casefold(),
    )
    mascot_poses = []
    backgrounds = []
    topic_icons = []
    ui_badges = []
    fonts = []

    for path in files:
        relative = path.relative_to(scene_art_dir)
        parts = tuple(part.casefold() for part in relative.parts)
        stem = path.stem.casefold()
        extension = path.suffix.casefold()
        is_image = extension in IMAGE_EXTENSIONS
        is_mascot = (
            stem in KNOWN_MASCOT_NAMES
            or stem.startswith("pose_")
            or (len(parts) == 1 and is_image)
            or any(
                marker in part
                for part in parts[:-1]
                for marker in ("robot", "mascot", "character", "pose")
            )
            or any(marker in stem for marker in ("robot", "mascot", "pose"))
        )
        is_background = (
            "kenny_bg" in parts
            or any(
                marker in part
                for part in parts[:-1]
                for marker in ("background", "scenery", "scene", "layer")
            )
            or stem.startswith(("background", "cloudlayer", "groundlayer"))
        )
        if is_image and is_mascot:
            mascot_poses.append(path)
        if is_image and is_background:
            backgrounds.append(path)

        if extension == ".ttf" and "kenney future" in path.name.casefold():
            fonts.append(path)
        if (
            "kenny_ui" in parts
            and extension == ".png"
            and stem
            in {
                "button_rectangle_depth_gloss",
                "button_round_depth_gloss",
                "star",
            }
        ):
            ui_badges.append(path)

        if (
            extension in ICON_EXTENSIONS
            and not is_mascot
            and not is_background
            and stem
            not in {
                "button_rectangle_depth_gloss",
                "button_round_depth_gloss",
                "star",
            }
        ):
            topic_icons.append(path)

    backgrounds.sort(key=_background_asset_sort_key)
    ui_badges.sort(key=_ui_badge_sort_key)
    fonts.sort(
        key=lambda path: (
            "narrow" not in path.name.casefold(),
            path.name.casefold(),
        )
    )
    return SceneArtAssets(
        tuple(mascot_poses),
        tuple(backgrounds),
        tuple(topic_icons),
        tuple(ui_badges),
        tuple(fonts),
    )


def _background_asset_sort_key(path: Path) -> tuple[int, str]:
    parts = tuple(part.casefold() for part in path.parts)
    if "retina" in parts:
        resolution_priority = 0
    elif "default" in parts:
        resolution_priority = 2
    else:
        resolution_priority = 1
    return resolution_priority, path.as_posix().casefold()


def _ui_badge_sort_key(path: Path) -> tuple[int, int, str]:
    parts = tuple(part.casefold() for part in path.parts)
    color_priority = 0 if "yellow" in parts else 1
    scale_priority = 0 if "double" in parts else 1
    return color_priority, scale_priority, path.as_posix().casefold()


def _mascot_source_paths(
    scene_art_dir: Path,
    headline: str = "",
    summary: str = "",
    assets: Optional[SceneArtAssets] = None,
) -> list[Path]:
    assets = assets or _discover_scene_art_assets(scene_art_dir)
    pose_paths = list(assets.mascot_poses)
    if not pose_paths:
        raise FileNotFoundError(
            f"No robot mascot artwork found recursively under {scene_art_dir}"
        )

    named_poses = {
        path.stem.casefold(): path
        for path in pose_paths
    }
    if any(path.stem.casefold().startswith("pose_") for path in pose_paths):
        generic_poses = sorted(
            (
                path
                for path in pose_paths
                if path.stem.casefold().startswith("pose_")
            ),
            key=lambda path: path.as_posix().casefold(),
        )
        return [generic_poses[index % len(generic_poses)] for index in range(4)]

    topic = _topic_scene(f"{headline} {summary}")
    panel_three_preferences = (
        (topic, "checkmark", "health")
        if topic != "magnifier"
        else ("checkmark", "health")
    )
    panel_preferences = (
        ("newspaper",),
        ("magnifier",),
        panel_three_preferences,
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
                for later_preferences in panel_preferences[panel_index + 1 :]
                for name in later_preferences
            }
            source = next(
                (
                    path
                    for path in pose_paths
                    if path not in selected
                    and path.stem.casefold() not in later_names
                ),
                None,
            )
        if source is None:
            source = next(
                (path for path in pose_paths if path not in selected),
                pose_paths[len(selected) % len(pose_paths)],
            )
        selected.append(source)
    return selected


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


def _background_prompt(panel_index: int) -> str:
    scene = (
        "bright sky-blue city street with a clear yellow sidewalk and distant "
        "buildings, open space near the lower-right corner"
        if panel_index == 0
        else "sunny open city-park landscape with distant buildings and a clear horizon"
    )
    return (
        "empty 2D cel-shaded comic scenery background, architecture or "
        "landscape only, NO robots, NO people, NO characters, NO figures, "
        "NO text, NO signs, wide shot; "
        + scene
        + "; no watermarks, speech bubbles, captions, or borders"
    )


def _build_panels(headline: str, summary: str) -> list[Panel]:
    summary_sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+", summary)
        if sentence.strip() and sentence.casefold() != headline.casefold()
    ]
    hook = _short_story_line(headline)
    core_fact = _short_story_line(
        summary_sentences[0] if summary_sentences else headline
    )
    later_sentences = summary_sentences[1:]
    metric_sentence = next(
        (sentence for sentence in later_sentences if _has_metric_or_impact(sentence)),
        None,
    )
    if metric_sentence is None:
        metric_sentence = next(
            iter(later_sentences),
            summary_sentences[0] if summary_sentences else headline,
        )
    key_impact = _short_panel_three_line(metric_sentence)
    closer = _closer_question(headline)
    story_lines = (hook, core_fact, key_impact, closer)
    panel_two_caption = _takeaway_caption(
        f"{story_lines[1]} {summary} {headline}"
    )
    panel_four_caption = _takeaway_caption(
        f"{headline} {key_impact} {summary}"
    )
    if panel_four_caption == panel_two_caption:
        year = _olympic_year(f"{headline} {summary}")
        if year:
            panel_four_caption = f"{year} OLYMPICS"
        else:
            panel_four_caption = _takeaway_caption(key_impact)
            if panel_four_caption == panel_two_caption:
                panel_four_caption = "KEY IMPACT"
    return [
        Panel(
            dialogue=story_lines[index],
            prompt=_background_prompt(index),
            caption=(
                panel_two_caption
                if index == 1
                else (
                    panel_four_caption
                    if index == 3
                    else None
                )
            ),
        )
        for index in range(4)
    ]


def _has_metric_or_impact(text: str) -> bool:
    return bool(
        re.search(
            r"\b\d[\d,.]*\s?(?:%|percent|minutes?|hours?|days?|weeks?|months?|years?)\b"
            r"|\b(?:impact|affects?|improves?|reduces?|increases?|cuts?|saves?|"
            r"reaches?|reached|rises?|falls?|fell|growth|decline|results?)\b",
            text,
            re.IGNORECASE,
        )
    )


def _olympic_year(text: str) -> Optional[str]:
    for pattern in (
        r"\b(20\d{2})\s+(?:(?:summer|winter)\s+)?olympic\w*\b",
        r"\bolympic\w*(?:\s+(?:in|for|of))?\s+(20\d{2})\b",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _closer_question(headline: str) -> str:
    lowered_headline = headline.casefold()
    if (
        "olympic" in lowered_headline
        and "india" in lowered_headline
        and re.search(r"\b(?:host|hosting|bid)\b", lowered_headline)
    ):
        year = _olympic_year(headline)
        if year:
            return f"Could India host the Olympics in {year}?"
        return "Could India host the Olympics in the future?"

    ignored = {
        "a", "after", "an", "and", "are", "as", "at", "be", "been", "before",
        "but", "by", "can", "could", "for", "from", "has", "have", "in", "into",
        "is", "it", "may", "might", "of", "on", "or", "should", "the", "their",
        "to", "was", "were", "will", "with", "when", "what", "who", "where",
        "why", "how", "speaks", "speaking", "believes", "says", "said", "must",
        "plans", "plan", "could", "would", "should", "new", "speed",
    }
    words = [
        word.strip(".,:;!?()[]{}\"'")
        for word in headline.split()
    ]
    topic_words = [word for word in words if word and word.casefold() not in ignored]
    topic = " ".join(topic_words[-3:]) or "this development"
    return f"How could {topic} change daily life?"


def _is_complete_question(text: str) -> bool:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text)
    return (
        len(words) >= 4
        and text.rstrip().endswith("?")
        and not re.search(
            r"\babout\s+(?:when|where|who|why|how)\b",
            text,
            re.IGNORECASE,
        )
        and words[0].casefold()
        in {
            "can", "could", "did", "do", "does", "how", "is", "are", "what",
            "might", "should", "when", "where", "who", "why", "will", "would",
        }
    )


def _short_story_line(text: str) -> str:
    line = text.strip().rstrip(".!?")
    return line.rstrip(".,;:!?") + "."


def _short_panel_three_line(text: str, max_chars: int = 95) -> str:
    cleaned = _clean_text(text)
    sentence = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)[0].strip()
    if not sentence:
        return ""
    ending = sentence[-1] if sentence[-1] in ".!?" else "."
    sentence = sentence.rstrip(".!?")
    available_chars = max_chars - len(ending)
    if len(sentence) > available_chars:
        clipped = sentence[:available_chars]
        boundary = clipped.rfind(" ")
        if boundary > 0:
            sentence = clipped[:boundary].rstrip(" ,;:")
        else:
            sentence = "Key update"
        ending = "."
    return sentence + ending


def _story_caption(line: str, max_words: int = 4) -> str:
    ignored = {
        "a", "an", "and", "are", "as", "at", "for", "from", "in", "is",
        "could", "does", "how", "mean", "new", "of", "on", "or", "the",
        "to", "was", "were", "what", "with", "would", "you", "your",
    }
    words = re.findall(
        r"\$?\d[\d,]*(?:\.\d+)?%?|[A-Za-z]+(?:['-][A-Za-z]+)*",
        line,
    )
    selected = [
        word for word in words if word.casefold() not in ignored
    ][:max_words]
    for word in words:
        if len(selected) >= min(max_words, 3):
            break
        if word.casefold() not in {item.casefold() for item in selected}:
            selected.append(word)
    return " ".join(selected).upper()


def _takeaway_caption(text: str, max_words: int = 3) -> str:
    cleaned = _clean_text(text)
    lowered = cleaned.casefold()
    if "olympic" in lowered:
        if re.search(r"\b(?:host|hosting)\b", lowered):
            return "OLYMPIC HOSTING"
        if re.search(r"\bbid\b", lowered):
            return "OLYMPIC BID"
        return "OLYMPIC GAMES"
    if "sports" in lowered and "reform" in lowered:
        return "SPORTS REFORM"

    ignored = {
        "a", "about", "after", "an", "and", "are", "as", "at", "be", "been",
        "before", "but", "by", "can", "could", "do", "does", "did", "for",
        "from", "has", "have", "had", "how", "in", "into", "is", "it", "may",
        "might", "must", "new", "of", "on", "or", "should", "says", "said",
        "speaks", "speaking", "the", "their", "to", "was", "were", "what",
        "when", "where", "which", "who", "why", "will", "with", "would",
        "believes", "expects", "expected", "plans", "planned", "wants",
        "reached", "reaches", "improves", "improved", "reduces", "reduced",
        "increases", "increased", "www", "com", "http", "https", "timesofindia",
        "indiatimes", "toi", "toisa",
    }
    words = re.findall(
        r"\$?\d[\d,]*(?:\.\d+)?%?|[A-Za-z]+(?:['-][A-Za-z]+)*",
        cleaned,
    )
    selected = [
        word for word in words if word.casefold() not in ignored
    ][:max_words]
    return " ".join(selected).upper() if len(selected) >= 2 else "KEY UPDATE"


def _generate_story_copy(
    headline: str,
    summary: str,
    account_id: Optional[str],
    api_token: Optional[str],
) -> Optional[tuple[list[str], dict[int, str], Optional[str]]]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key and not (account_id and api_token):
        return None

    prompt = (
        "Write a four-panel news comic arc: panel 1 is a headline hook; panel "
        "2 states the core development; panel 3 gives a key number, timeline, "
        "or impact; panel 4 gives a concrete next-step milestone or asks a "
        "direct, thought-provoking question grounded in the story. Keep every "
        "panel a complete sentence of 6 to 10 words. Add two short uppercase "
        "distinct 2-3 word uppercase takeaway captions for panels 2 and 4; "
        "do not repeat panel 4's bubble. Use only facts stated in the title "
        "and summary. "
        "Return raw JSON only, with exactly these keys: panels (a list of four "
        "strings), banner (a string), and captions (a list of two strings). "
        "Do not use markdown fences or add commentary. Title: "
        f"{headline}\nSummary: {summary}"
    )
    try:
        if api_key:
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
        else:
            response = requests.post(
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{account_id}/ai/run/@cf/meta/llama-3.1-8b-instruct-fp8-fast",
                headers={"Authorization": f"Bearer {api_token}"},
                json={
                    "messages": [
                        {"role": "system", "content": "Return only the requested JSON."},
                        {"role": "user", "content": prompt},
                    ]
                },
                timeout=30,
            )
            response.raise_for_status()
            result = response.json()["result"]
            raw_response = result.get("response")
        payload = _parse_story_json(raw_response)
        story_copy = _normalize_story_copy(payload, headline, summary)
        if story_copy is None:
            raise ValueError("Generated story copy did not match the required format")
        return story_copy
    except (
        requests.RequestException,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
    ) as error:
        print(f"Story-specific copy generation failed; using extracted story facts: {error}")
        return None


def _parse_story_json(raw_response) -> dict:
    if isinstance(raw_response, dict):
        return raw_response
    if not isinstance(raw_response, str):
        raise TypeError("Story copy response must be a JSON object or string")

    text = re.sub(r"```(?:\s*json)?", "", raw_response, flags=re.IGNORECASE)
    search_from = 0
    while True:
        start = text.find("{", search_from)
        if start < 0:
            break
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            character = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif character == "\\":
                    escaped = True
                elif character == '"':
                    in_string = False
            elif character == '"':
                in_string = True
            elif character == "{":
                depth += 1
            elif character == "}":
                depth -= 1
                if depth == 0:
                    search_from = index + 1
                    try:
                        payload = json.loads(text[start : index + 1])
                    except json.JSONDecodeError:
                        break
                    if isinstance(payload, dict):
                        return payload
                    break
        else:
            search_from = start + 1
    raise ValueError("Story copy response contained an incomplete JSON object")


def _normalize_story_copy(
    payload: dict, headline: str, summary: str
) -> Optional[tuple[list[str], dict[int, str], Optional[str]]]:
    if not isinstance(payload, dict):
        return None
    panels = payload.get("panels", payload.get("dialogues"))
    if (
        not isinstance(panels, list)
        or len(panels) != 4
        or any(
            not isinstance(panel, str)
            or not panel.strip(" \t\r\n.,;:!?")
            for panel in panels
        )
    ):
        return None

    panels = [_trim_generated_line(panel) for panel in panels]
    panels[2] = _short_panel_three_line(panels[2])
    if not _is_complete_question(panels[3]):
        panels[3] = _closer_question(headline)
    raw_captions = payload.get("captions")
    captions = {}
    story_text = f"{headline} {summary}"
    for caption_index, panel_index in enumerate((1, 3)):
        raw_caption = None
        if (
            isinstance(raw_captions, list)
            and len(raw_captions) > caption_index
            and isinstance(raw_captions[caption_index], str)
        ):
            raw_caption = raw_captions[caption_index]
        captions[panel_index] = _normalize_caption(
            raw_caption,
            story_text,
            max_words=3,
        )
        if panel_index == 3 and _caption_repeats_dialogue(
            captions[panel_index],
            panels[panel_index],
        ):
            fallback_caption = _build_panels(headline, summary)[3].caption
            if fallback_caption is not None:
                captions[panel_index] = fallback_caption

    if captions[1] == captions[3]:
        fallback_caption = _build_panels(headline, summary)[3].caption
        captions[3] = (
            fallback_caption
            if fallback_caption and fallback_caption != captions[1]
            else "KEY IMPACT"
        )

    raw_banner = payload.get("banner")
    banner = (
        _complete_short_label(_clean_text(raw_banner), 2, 4)
        if isinstance(raw_banner, str)
        else None
    )
    return panels, captions, banner


def _caption_repeats_dialogue(caption: str, dialogue: str) -> bool:
    caption_words = re.findall(r"[a-z0-9$%]+", caption.casefold())
    dialogue_words = re.findall(r"[a-z0-9$%]+", dialogue.casefold())
    return bool(caption_words) and caption_words == dialogue_words[: len(caption_words)]


def _normalize_caption(
    caption: Optional[str],
    story_text: str,
    max_words: int = 4,
) -> str:
    cleaned_caption = _clean_text(caption or "")
    normalized_caption = cleaned_caption.strip(" .,:;!?").upper()
    if normalized_caption.startswith(("READ MORE", "KEY FACT")):
        cleaned_caption = ""
    complete_caption = _complete_short_label(cleaned_caption, 2, max_words)
    if complete_caption is not None:
        return complete_caption.upper()
    return _takeaway_caption(story_text, max_words=max_words)


def _complete_short_label(
    text: str, minimum_words: int, maximum_words: int
) -> Optional[str]:
    words = text.split()
    if not minimum_words <= len(words) <= maximum_words:
        return None
    dangling_words = {
        "a", "an", "and", "as", "at", "but", "by", "for", "from",
        "in", "into", "of", "on", "or", "the", "to", "with", "could",
        "may", "might", "will", "would", "believes", "says", "said", "when",
        "speaks", "speaking", "must", "should", "plans", "planned",
    }
    if words[-1].strip(".,;:!?").casefold() in dangling_words:
        return None
    return text


def _trim_generated_line(text: str) -> str:
    cleaned = _clean_text(text)
    sentence = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)[0].strip()
    if not sentence:
        return ""
    ending = sentence[-1]
    punctuation = ending if ending in ".!?" else "."
    return sentence.rstrip(".,;:!?") + punctuation


def _banner_title(headline: str) -> str:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", headline)
    while words and words[0].casefold() in {"a", "an", "the"}:
        words.pop(0)
    title_words = words[:3]
    dangling_words = {
        "a", "an", "and", "as", "at", "but", "by", "for", "from",
        "in", "into", "of", "on", "or", "the", "to", "with", "could",
        "may", "might", "will", "would",
    }
    while len(title_words) > 2 and title_words[-1].casefold() in dangling_words:
        title_words.pop()
    if len(title_words) == 1:
        title_words.append("News")
    if not title_words:
        title_words = ["News", "Update"]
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


def _font(
    size: int,
    bold: bool = False,
    asset_fonts: tuple[Path, ...] = (),
) -> ImageFont.ImageFont:
    for path in asset_fonts:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    names = (
        (
            "Impact.ttf",
            "impact.ttf",
            "DejaVuSansCondensed-Bold.ttf",
            "arialbd.ttf",
        )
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
        candidate = f"{current} {word}".strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [""]


def _draw_local_background(
    panel_index: int,
    scene_art_dir: Path = SCENE_ART_DIR,
    assets: Optional[SceneArtAssets] = None,
) -> Image.Image:
    assets = assets or _discover_scene_art_assets(scene_art_dir)
    background_names = (
        ("backgroundempty", "backgroundcolorgrass")
        if panel_index == 0
        else ("backgroundcolorgrass", "backgroundempty")
    )
    full_backgrounds = [
        path
        for path in assets.backgrounds
        if path.parent.name.casefold() == "backgrounds"
    ]
    for background_name in background_names:
        source = next(
            (
                path
                for path in full_backgrounds
                if path.stem.casefold() == background_name
            ),
            None,
        )
        if source is not None:
            try:
                with Image.open(source) as image:
                    return ImageOps.fit(
                        image.convert("RGB"),
                        PANEL_SIZE,
                        method=Image.Resampling.LANCZOS,
                    )
            except OSError:
                continue

    if panel_index == 3:
        scenery_names = {"cloudlayer1", "hills", "groundlayer1"}
        if any(path.stem.casefold() in scenery_names for path in assets.backgrounds):
            image = Image.new("RGBA", PANEL_SIZE, "#7BC8F6")
            _draw_scenery_layers(image, assets.backgrounds)
            return image.convert("RGB")

    if full_backgrounds:
        try:
            with Image.open(full_backgrounds[0]) as image:
                return ImageOps.fit(
                    image.convert("RGB"),
                    PANEL_SIZE,
                    method=Image.Resampling.LANCZOS,
                )
        except OSError:
            pass

    base_color = "#7BC8F6" if panel_index in (0, 3) else "#F9D95C"
    image = Image.new("RGBA", PANEL_SIZE, base_color)
    _draw_scenery_layers(image, assets.backgrounds)
    return image.convert("RGB")


def _draw_studio_background() -> Image.Image:
    background = Image.new("RGBA", PANEL_SIZE, "#F9D95C")
    spotlight = Image.new("RGBA", PANEL_SIZE, (0, 0, 0, 0))
    ImageDraw.Draw(spotlight).ellipse(
        (70, -35, 540, 405),
        fill=(255, 249, 218, 76),
    )
    background.alpha_composite(spotlight.filter(ImageFilter.GaussianBlur(52)))
    return background.convert("RGB")


def _draw_scenery_layers(
    image: Image.Image, background_paths: tuple[Path, ...]
) -> None:
    layer_positions = {
        "cloudlayer1": (0, 60, (PANEL_SIZE[0], 220)),
        "hills": (0, 205, (PANEL_SIZE[0], 190)),
        "groundlayer1": (0, 270, (PANEL_SIZE[0], 180)),
    }
    for layer_name, (left, top, size) in layer_positions.items():
        path = next(
            (
                candidate
                for candidate in background_paths
                if candidate.stem.casefold() == layer_name
            ),
            None,
        )
        if path is None:
            continue
        try:
            with Image.open(path) as source:
                layer = source.convert("RGBA").resize(
                    size,
                    Image.Resampling.LANCZOS,
                )
            image.alpha_composite(layer, (left, top))
        except OSError:
            continue


def _topic_icon_path(
    assets: SceneArtAssets,
    headline: str,
    summary: str,
) -> Optional[Path]:
    story_text = f"{headline} {summary}".casefold()
    topic = _topic_scene(story_text)
    topic_keywords = TOPIC_SCENES.get(topic, (topic, (topic,)))[1]
    candidates = []
    for path in assets.topic_icons:
        searchable = path.as_posix().casefold()
        score = 0
        if topic in path.stem.casefold():
            score += 10
        for keyword in topic_keywords:
            if re.search(r"\b" + re.escape(keyword.casefold()) + r"\b", searchable):
                score += 2
        if score:
            candidates.append((score, path.as_posix().casefold(), path))
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1]))[2]


def _load_asset_image(path: Path) -> Optional[Image.Image]:
    if path.suffix.casefold() == ".svg":
        try:
            renderer = getattr(importlib.import_module("cairosvg"), "svg2png", None)
        except ImportError:
            return None
        if renderer is None:
            return None
        try:
            image_bytes = renderer(
                bytestring=path.read_bytes(),
                output_width=256,
                output_height=256,
            )
        except (OSError, ValueError, RuntimeError):
            return None
        try:
            with Image.open(io.BytesIO(image_bytes)) as image:
                return image.convert("RGBA")
        except (OSError, ValueError):
            return None
    try:
        with Image.open(path) as image:
            return image.convert("RGBA")
    except (OSError, ValueError):
        return None


def _draw_topic_prop(
    draw: ImageDraw.ImageDraw, topic: str, prop_left: int, prop_top: int
) -> None:
    ink = COLORS["ink"]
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
    elif topic == "law":
        draw.line((prop_left + 45, prop_top + 8, prop_left + 45, prop_top + 74), fill=ink, width=5)
        draw.line((prop_left + 17, prop_top + 27, prop_left + 73, prop_top + 27), fill=ink, width=5)
        draw.line((prop_left + 20, prop_top + 27, prop_left + 8, prop_top + 54), fill=ink, width=3)
        draw.line((prop_left + 70, prop_top + 27, prop_left + 82, prop_top + 54), fill=ink, width=3)
        draw.arc((prop_left - 1, prop_top + 43, prop_left + 25, prop_top + 60), 0, 180, fill=ink, width=3)
        draw.arc((prop_left + 57, prop_top + 43, prop_left + 83, prop_top + 60), 0, 180, fill=ink, width=3)
        draw.line((prop_left + 23, prop_top + 75, prop_left + 67, prop_top + 75), fill=ink, width=5)
    elif topic == "battery":
        draw.rounded_rectangle(
            (prop_left + 5, prop_top + 8, prop_left + 76, prop_top + 68),
            radius=8,
            fill="#51A875",
            outline=ink,
            width=4,
        )
        draw.rectangle(
            (prop_left + 29, prop_top, prop_left + 52, prop_top + 10),
            fill=ink,
        )
        draw.polygon(
            (
                (prop_left + 43, prop_top + 17),
                (prop_left + 29, prop_top + 41),
                (prop_left + 41, prop_top + 41),
                (prop_left + 35, prop_top + 59),
                (prop_left + 53, prop_top + 34),
                (prop_left + 42, prop_top + 34),
            ),
            fill="#F9D95C",
            outline=ink,
        )
    else:
        draw.rounded_rectangle(
            (prop_left + 5, prop_top + 4, prop_left + 76, prop_top + 76),
            radius=12,
            fill="#FFF9E9",
            outline=ink,
            width=4,
        )
        draw.ellipse(
            (prop_left + 24, prop_top + 19, prop_left + 55, prop_top + 50),
            outline=ink,
            width=5,
        )
        draw.line(
            (prop_left + 49, prop_top + 46, prop_left + 68, prop_top + 65),
            fill=ink,
            width=6,
        )


def _metric_callout_text(headline: str, summary: str) -> str:
    story_text = _clean_text(f"{headline} {summary}")
    year = _olympic_year(story_text)
    if year:
        return f"{year} OLYMPICS"

    ordinal = re.search(
        r"\b(\d+(?:st|nd|rd|th))\s+(gold|medal|place)\b",
        story_text,
        re.IGNORECASE,
    )
    if ordinal:
        return f"{ordinal.group(1)} {ordinal.group(2)}".upper()

    metric_pattern = re.compile(
            r"(?<!\w)(\$)?(\d[\d,]*(?:\.\d+)?)\s*"
        r"(%|percent|million|billion|minutes?|hours?|days?|weeks?|months?|years?)"
        r"(?![A-Za-z])"
        r"(?:\s+(faster|slower|higher|lower|stronger|quicker))?",
        re.IGNORECASE,
    )
    metrics = list(metric_pattern.finditer(story_text))

    def format_metric(metric: re.Match[str]) -> str:
        currency, amount, unit, comparison = metric.groups()
        if unit.casefold() == "percent" or unit == "%":
            value = f"{currency or ''}{amount}%"
        else:
            value = f"{currency or ''}{amount} {unit}"
        if comparison:
            value += f" {comparison}"
        return value.upper()

    if len(metrics) >= 2:
        return f"{format_metric(metrics[0])} IN {format_metric(metrics[1])}"
    if metrics:
        return format_metric(metrics[0])

    return _takeaway_caption(headline, max_words=2)


def _draw_studio_content(
    panel: Image.Image,
    panel_index: int,
    headline: str,
    summary: str,
    assets: Optional[SceneArtAssets] = None,
) -> None:
    assets = assets or _discover_scene_art_assets(SCENE_ART_DIR)
    if panel_index == 1:
        draw = ImageDraw.Draw(panel)
        draw.ellipse(
            (408, 148, 574, 314),
            fill="#FFF9E9",
            outline=COLORS["ink"],
            width=4,
        )
        icon_path = _topic_icon_path(assets, headline, summary)
        icon = _load_asset_image(icon_path) if icon_path is not None else None
        if icon is None:
            _draw_topic_prop(
                draw,
                _topic_scene(f"{headline} {summary}"),
                447,
                190,
            )
        else:
            icon = ImageOps.contain(
                icon,
                (126, 126),
                method=Image.Resampling.LANCZOS,
            )
            panel.alpha_composite(
                icon,
                (
                    491 - icon.width // 2,
                    231 - icon.height // 2,
                ),
            )
    elif panel_index == 2:
        draw = ImageDraw.Draw(panel)
        left, top, right, bottom = 378, 160, 578, 282
        badge_path = next(
            (
                path
                for path in assets.ui_badges
                if path.stem.casefold() == "button_rectangle_depth_gloss"
            ),
            None,
        )
        badge = _load_asset_image(badge_path) if badge_path is not None else None
        if badge is not None:
            badge = ImageOps.fit(
                badge,
                (right - left, bottom - top),
                method=Image.Resampling.LANCZOS,
            )
            panel.alpha_composite(badge, (left, top))
        else:
            draw.rounded_rectangle(
                (left, top, right, bottom),
                radius=22,
                fill="#FFD84D",
                outline=COLORS["ink"],
                width=4,
            )
        star_path = next(
            (path for path in assets.ui_badges if path.stem.casefold() == "star"),
            None,
        )
        star = _load_asset_image(star_path) if star_path is not None else None
        if star is not None:
            star = ImageOps.contain(
                star,
                (48, 48),
                method=Image.Resampling.LANCZOS,
            )
            panel.alpha_composite(star, (right - star.width + 3, top - 24))

        text = _metric_callout_text(headline, summary)
        font_size = 24
        font = _font(font_size, bold=True)
        max_width = right - left - 34
        lines = _wrap_text(draw, text, font, max_width)
        line_height = font_size + 3
        while (
            len(lines) * line_height > bottom - top - 20
            or any(draw.textbbox((0, 0), line, font=font)[2] > max_width for line in lines)
        ) and font_size > 10:
            font_size -= 1
            font = _font(font_size, bold=True)
            lines = _wrap_text(draw, text, font, max_width)
            line_height = font_size + 3
        text_height = len(lines) * line_height
        text_top = top + (bottom - top - text_height) // 2
        for line in lines:
            bounds = draw.textbbox((0, 0), line, font=font)
            text_left = left + (right - left - (bounds[2] - bounds[0])) // 2
            draw.text((text_left, text_top), line, fill=COLORS["ink"], font=font)
            text_top += line_height


def _draw_speech_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
) -> None:
    text = text.upper()
    left, top = 270, 14
    right, bottom = PANEL_SIZE[0] - 18, 128
    tail_start = (left + 30, bottom - 5)
    tail_end = (left + 82, bottom - 5)
    tail_tip = (MASCOT_MOUTH[0] + 35, MASCOT_MOUTH[1] - 30)
    draw.polygon((tail_start, tail_tip, tail_end), fill="white")
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=38,
        fill="white",
        outline="#111111",
        width=3,
    )
    draw.line((tail_start, tail_tip), fill="#111111", width=3)
    draw.line((tail_tip, tail_end), fill="#111111", width=3)
    inner_width = right - left - 28
    inner_height = bottom - top - 20
    font_size = 21
    font = _font(font_size, bold=True)
    line_height = font_size + 4
    lines = _wrap_text(draw, text, font, inner_width)
    while (
        len(lines) * line_height > inner_height
        or any(draw.textbbox((0, 0), line, font=font)[2] > inner_width for line in lines)
    ) and font_size > 8:
        font_size -= 1
        line_height = font_size + 4
        font = _font(font_size, bold=True)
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
    font_size = 20
    font = _font(font_size, bold=True)
    lines = _wrap_text(draw, caption, font, PANEL_SIZE[0] - 24)
    while (
        any(
            draw.textbbox((0, 0), line, font=font)[2] > PANEL_SIZE[0] - 24
            for line in lines
        )
        and font_size > 8
    ):
        font_size -= 1
        font = _font(font_size, bold=True)
        lines = _wrap_text(draw, caption, font, PANEL_SIZE[0] - 24)
    sample_bounds = draw.textbbox((0, 0), "AG", font=font)
    line_height = sample_bounds[3] - sample_bounds[1] + 4
    top = panel_y + PANEL_SIZE[1] - line_height * len(lines) - 10
    for line in lines:
        bounds = draw.textbbox((0, 0), line, font=font)
        left = panel_x + PANEL_SIZE[0] - (bounds[2] - bounds[0]) - 12
        draw.text(
            (left, top),
            line,
            fill=COLORS["ink"],
            font=font,
            stroke_width=2,
            stroke_fill="white",
        )
        top += line_height


def _compose(
    backgrounds: list[Image.Image],
    mascots: list[Image.Image],
    panels: list[Panel],
    banner_title: str,
    source_url: str,
    headline: str,
    summary: str,
    assets: SceneArtAssets,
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
        _draw_studio_content(panel, index, headline, summary, assets)
        shadow = Image.new("RGBA", PANEL_SIZE, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).ellipse(
            (54, PANEL_SIZE[1] - 32, 270, PANEL_SIZE[1] - 7),
            fill=(28, 35, 44, 90),
        )
        panel.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))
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
    force_refresh: bool = False,
) -> ComicResult:
    """Public convenience function; existing comic generators remain unchanged."""
    return CloudflareComicGenerator(cache_dir, scene_art_dir).generate(
        story_id,
        headline,
        summary,
        source_url,
        force_refresh=force_refresh,
    )


def run_live_preview(force_refresh: bool = False) -> int:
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
        force_refresh=force_refresh,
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
        raise SystemExit(run_live_preview(force_refresh=True))
    print("Run test_cf_comic.py for offline tests, or add --live for Cloudflare generation.")
