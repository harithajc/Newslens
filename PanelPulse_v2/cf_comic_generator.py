"""Generate vibrant 4-panel news comics with context-matched robot poses + parallel FLUX scenes."""
from __future__ import annotations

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
    "mascot_excited",
    "mascot_pointing",
    "mascot_shocked",
    "mascot_thinking",
    "mascot_thumbsup",
    "money",
    "newspaper",
    "newspaper_calm",
    "school",
    "sports",
    "transport",
    "warning",
    "weather",
}

# Domain-specific poses that only appear when the story actually matches that domain
DOMAIN_RESTRICTED_POSES = {
    "health",
    "law",
    "money",
    "school",
    "sports",
    "transport",
    "warning",
    "weather",
}

# Each entry: (topic_key, matching_mascot_pose, keywords, main_subject_visual, backdrop_setting, closer_line)
TOPIC_SCENES = {
    "warning": (
        "warning",
        "warning",
        (
            "accident",
            "crash",
            "fire",
            "blast",
            "earthquake",
            "avalanche",
            "landslide",
            "rockslide",
            "alert",
            "safety",
            "rescue",
            "emergency",
            "danger",
            "warning",
        ),
        "an illuminated warning sign, rescue snowplow machinery, and a bright golden safety shield",
        "a dramatic snow-covered mountain highway with safety beacons under clear daylight",
        "Staying alert and following safety advisories helps protect everyone!",
    ),
    "cinema": (
        "cinema",
        "checkmark",
        (
            "film",
            "films",
            "movie",
            "movies",
            "actor",
            "actress",
            "director",
            "sci-fi",
            "science-fiction",
            "hollywood",
            "bollywood",
            "cinema",
            "trailer",
            "series",
            "netflix",
            "a24",
            "filming",
            "oscar",
        ),
        "a professional cinema camera on a tripod, a movie clapperboard, and glowing studio spotlights",
        "a futuristic sci-fi movie studio soundstage with starry backdrop, lighting rigs, and film reels",
        "Movie fans can look forward to this upcoming release!",
    ),
    "wildlife": (
        "wildlife",
        "weather",
        (
            "tiger",
            "tigers",
            "leopard",
            "elephant",
            "wildlife",
            "forest",
            "sanctuary",
            "zoo",
            "bear",
            "lion",
            "deer",
            "animal",
            "tranquilliser",
            "poaching",
        ),
        "a majestic orange Bengal tiger with black stripes walking through tall jungle grass",
        "lush green forest trees, dense foliage, and dappled sunlight in a wildlife reserve",
        "Protecting wildlife keeps our ecosystems thriving!",
    ),
    "music": (
        "music",
        "checkmark",
        (
            "singer",
            "singers",
            "concert",
            "music",
            "musical",
            "song",
            "songs",
            "album",
            "vocalist",
            "band",
            "stage",
            "choir",
            "rapper",
            "melody",
            "guitar",
            "musician",
        ),
        "a vintage silver microphone on a stand, an electric guitar, and floating golden musical notes",
        "a vibrant concert stage with purple and gold spotlights, giant speakers, and velvet curtains",
        "Live music continues to bring audiences together!",
    ),
    "literature": (
        "literature",
        "school",
        (
            "quote",
            "quotes",
            "literature",
            "author",
            "writer",
            "book",
            "books",
            "novel",
            "poem",
            "poetry",
            "essay",
            "philosophy",
            "wisdom",
            "baldwin",
            "storyteller",
        ),
        "open vintage hardcover books, a warm glowing brass desk lamp, and floating golden pages",
        "a cozy warm wooden library with tall bookshelves and soft sunlit windows",
        "A timeless thought worth reflecting on today!",
    ),
    "society": (
        "society",
        "closing_calm",
        (
            "kindness",
            "compassion",
            "peace",
            "peaceful",
            "humanity",
            "harmony",
            "empathy",
            "community",
            "charity",
            "volunteer",
            "together",
            "rebuilding",
            "social",
            "love",
        ),
        "newly planted green saplings, glowing warm lanterns, and colorful community benches",
        "a sunny green community park with blooming flowers, stone pathways, and golden sunlight",
        "Small acts of kindness can spark real change!",
    ),
    "space": (
        "space",
        "transport",
        ("isro", "nasa", "rocket", "satellite", "space", "moon", "mars", "orbit", "astronaut", "telescope"),
        "a sleek white-and-orange space rocket launching with glowing golden thrusters and a satellite",
        "a starry deep-blue night sky above a coastal launchpad with glowing clouds",
        "Another exciting leap forward in space exploration!",
    ),
    "politics": (
        "politics",
        "law",
        ("minister", "parliament", "election", "government", "policy", "bill", "cabinet", "pm", "cm", "summit"),
        "a grand domed parliament building with fluttering flags and an official podium",
        "a bright sunlit civic avenue lined with trees and classical government architecture",
        "Policy decisions like this shape what comes next!",
    ),
    "environment": (
        "environment",
        "weather",
        ("environment", "nature", "tree", "trees", "pollution", "river", "lake", "green", "solar", "earth"),
        "lush green saplings, clean sparkling river water, and bright blue solar panels",
        "a sunlit green valley with hills, clean blue skies, and blooming wildflowers",
        "Every green step helps build a cleaner tomorrow!",
    ),
    "health": (
        "health",
        "health",
        ("health", "hospital", "doctor", "vaccine", "patient", "medical", "fitness", "psychology", "mental"),
        "a glowing turquoise wellness monitor, colorful heart-and-mind icons, and medical kit",
        "a bright clean modern clinic room with warm sunlight and green plants",
        "Good health habits make a lasting difference!",
    ),
    "weather": (
        "weather",
        "weather",
        ("rain", "flood", "storm", "weather", "monsoon", "heat", "climate", "cyclone"),
        "a bright red umbrella, dramatic rain clouds, golden sun, and weather radar screen",
        "a colorful outdoor town street under dramatic sky clouds and weather beams",
        "Keep an eye on the forecast and stay prepared!",
    ),
    "school": (
        "school",
        "school",
        ("school", "college", "student", "university", "exam", "education", "study", "children", "parents"),
        "vibrant stacked textbooks, a sleek laptop, and a golden graduation cap",
        "a bright colorful school classroom and sunny campus courtyard",
        "Students and educators are watching this closely!",
    ),
    "law": (
        "law",
        "law",
        ("court", "judge", "verdict", "ruling", "law", "legal", "supreme", "property", "rights"),
        "gleaming golden scales of justice, a wooden gavel, and official law books",
        "a warm wooden courtroom interior with tall pillars and sunny windows",
        "Legal clarity shapes how rules work for everyone!",
    ),
    "sports": (
        "sports",
        "sports",
        ("cricket", "ipl", "wicket", "batsman", "bowler", "bcci", "football", "tournament", "goal", "medal", "olympic", "athlete"),
        "a gleaming golden championship trophy, cricket bat and ball, and stadium scoreboard",
        "a sunny green sports stadium with bright floodlights and vibrant stands",
        "Fans are cheering to see what happens next!",
    ),
    "battery": (
        "battery",
        "checkmark",
        ("battery", "charging", "electric car", "electric vehicle", "ev", "tech", "ai", "phone", "apple", "microsoft", "app"),
        "a sleek futuristic electric vehicle and glowing holographic circuit icons",
        "a bright colorful modern innovation lab with clean glass walls and daylight",
        "Technology keeps evolving faster than ever!",
    ),
    "money": (
        "money",
        "money",
        ("price", "rupee", "inflation", "economy", "tax", "debt", "market", "bank", "rbi", "budget", "box office"),
        "a glossy pink piggy bank, stacked shiny gold coins, and a bright emerald rising arrow",
        "a bright colorful financial district plaza with modern buildings and clear blue sky",
        "Smart planning helps navigate every economic shift!",
    ),
    "transport": (
        "transport",
        "transport",
        ("flight", "train", "metro", "airport", "traffic", "highway", "road", "rail", "bus"),
        "a sleek bright-red-and-blue modern metro train and colorful city route sign",
        "a sunny modern transit station with tracks, platform canopy, and city skyline",
        "Smoother travel makes daily commutes much easier!",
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
    pose_hint: Optional[str] = None


@dataclass(frozen=True)
class ComicResult:
    image: Image.Image
    used_image_provider: bool
    panels: tuple[Panel, ...]
    banner_title: str


class CloudflareComicGenerator:
    """Render a vibrant 4-panel comic with context-matched robot poses + parallel FLUX scenes."""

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
            f"my-robot-vibrant-v15:{story_id}".encode("utf-8")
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
        pose_hints: list[str] = []
        if generated_copy is not None:
            dialogues, scene_prompts, captions, generated_banner, pose_hints = generated_copy
            panels = [
                Panel(
                    dialogue=dialogues[index],
                    prompt=scene_prompts[index] if scene_prompts[index] else panel.prompt,
                    caption=captions.get(index, panel.caption),
                    pose_hint=pose_hints[index] if len(pose_hints) > index else None,
                )
                for index, panel in enumerate(panels)
            ]

        banner_title = generated_banner or _banner_title(clean_headline)
        mascots = self._load_mascot_cutouts(
            force_refresh=force_refresh,
            headline=clean_headline,
            summary=clean_summary,
            pose_hints=[p.pose_hint or "" for p in panels],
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
    ) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str], list[str]]]:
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
        story_copy: tuple[list[str], list[str], dict[int, str], Optional[str], list[str]],
    ) -> None:
        panels, scenes, captions, banner, poses = story_copy
        folder = self.cache_dir / story_key
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "story_copy.json").write_text(
            json.dumps(
                {
                    "panels": panels,
                    "scenes": scenes,
                    "banner": banner,
                    "poses": poses,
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
        pose_hints: Optional[list[str]] = None,
    ) -> list[Image.Image]:
        cutout_dir = self.cache_dir / "mascot_cutouts"
        source_paths = _select_semantic_poses(
            self.scene_art_dir,
            headline=headline,
            summary=summary,
            pose_hints=pose_hints or [],
        )
        cutouts = []
        for panel_index in range(4):
            source_path = source_paths[panel_index % len(source_paths)]
            relative_path = source_path.relative_to(self.scene_art_dir).as_posix()
            cache_identity = relative_path
            if source_path.stem.casefold() == "magnifier":
                cache_identity += "|lens-fill-e3f6ff-v1"
            elif source_path.stem.casefold().startswith("mascot_"):
                cache_identity += "|standalone-v2"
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


# ---- Semantic Robot Mascot Casting (Context-Matched, Uses New mascot_* Poses First) ----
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
            or stem.startswith(("pose_", "mascot_"))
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


def _matching_domain_poses(headline: str, summary: str) -> set[str]:
    """Return every domain-specific pose genuinely supported by the story text."""
    lowered = f"{headline} {summary}".casefold()
    allowed: set[str] = set()
    for _, pose_name, words, _, _, _ in TOPIC_SCENES.values():
        if pose_name in DOMAIN_RESTRICTED_POSES:
            if any(re.search(r"\b" + re.escape(w) + r"s?\b", lowered) for w in words):
                allowed.add(pose_name)
    return allowed


def _select_semantic_poses(
    scene_art_dir: Path,
    headline: str = "",
    summary: str = "",
    pose_hints: Optional[list[str]] = None,
) -> list[Path]:
    """Select 4 distinct robot poses that meaningfully fit the story's narrative arc and topic."""
    pose_paths = _discover_mascot_poses(scene_art_dir)
    if not pose_paths:
        raise FileNotFoundError(f"No robot mascot artwork found under {scene_art_dir}")

    standalone_pngs = [
        path
        for path in pose_paths
        if path.stem.casefold().startswith("mascot_")
        and path.suffix.casefold() == ".png"
    ]
    if len(standalone_pngs) >= 4:
        pose_paths = standalone_pngs

    named_poses = {path.stem.casefold(): path for path in pose_paths}
    if any(path.stem.casefold().startswith("pose_") for path in pose_paths):
        generic_poses = sorted(
            (p for p in pose_paths if p.stem.casefold().startswith("pose_")),
            key=lambda p: p.as_posix().casefold(),
        )
        return [generic_poses[index % len(generic_poses)] for index in range(4)]

    topic_key, primary_pose, _, _, _ = _topic_info(headline, summary)
    allowed_domains = _matching_domain_poses(headline, summary)

    # Prioritizes your new standalone mascot_* poses while falling back cleanly to existing sprites
    if topic_key == "warning" or "warning" in allowed_domains:
        secondary_domain = next(
            (p for p in ("transport", "weather", "health", "law") if p in allowed_domains),
            "mascot_thinking",
        )
        default_arc = (
            ("mascot_shocked", "warning", "newspaper"),
            ("mascot_thinking", "magnifier", "newspaper_calm"),
            (secondary_domain, "mascot_pointing", "checkmark", "newspaper_calm"),
            ("closing_calm", "mascot_thumbsup", "checkmark"),
        )
    elif topic_key in {"literature", "society"}:
        default_arc = (
            ("mascot_pointing", "newspaper_calm", "newspaper"),
            ("mascot_thinking", "school", "magnifier"),
            ("mascot_excited", "checkmark", "newspaper"),
            ("mascot_thumbsup", "closing_calm", "newspaper_calm"),
        )
    elif topic_key in {"cinema", "music", "battery"}:
        secondary_domain = next(
            (p for p in ("money", "transport", "school") if p in allowed_domains),
            "mascot_excited",
        )
        default_arc = (
            ("mascot_pointing", "newspaper", "newspaper_calm"),
            ("mascot_thinking", "magnifier", "newspaper_calm"),
            (secondary_domain, "mascot_excited", "checkmark"),
            ("mascot_thumbsup", "checkmark", "closing_calm"),
        )
    else:
        default_arc = (
            ("mascot_pointing", "newspaper", "newspaper_calm"),
            ("mascot_thinking", "magnifier", "newspaper_calm"),
            (primary_pose, "mascot_excited", "checkmark"),
            ("mascot_thumbsup", "closing_calm", "checkmark"),
        )

    selected: list[Path] = []
    for panel_index in range(4):
        candidates: list[str] = []

        # 1. Consider Llama's panel-specific pose suggestion if it is domain-safe for this story
        if pose_hints and panel_index < len(pose_hints):
            hint = pose_hints[panel_index].strip().casefold()
            if hint in named_poses:
                is_safe_domain = (
                    hint not in DOMAIN_RESTRICTED_POSES or hint in allowed_domains
                )
                if is_safe_domain:
                    candidates.append(hint)

        # 2. Fall back to the deterministic narrative arc for this panel
        candidates.extend(
            name
            for name in default_arc[panel_index]
            if name not in DOMAIN_RESTRICTED_POSES or name in allowed_domains
        )

        chosen = next(
            (
                named_poses[name]
                for name in candidates
                if name in named_poses and named_poses[name] not in selected
            ),
            None,
        )
        if chosen is None:
            neutral_fallbacks = (
                "mascot_pointing",
                "mascot_thinking",
                "mascot_excited",
                "mascot_thumbsup",
                "mascot_shocked",
                "newspaper",
                "magnifier",
                "checkmark",
                "closing_calm",
                "newspaper_calm",
            )
            chosen = next(
                (
                    named_poses[name]
                    for name in neutral_fallbacks
                    if name in named_poses
                    and name not in DOMAIN_RESTRICTED_POSES
                    and named_poses[name] not in selected
                ),
                None,
            )
            if chosen is None:
                chosen = next(
                    (
                        path
                        for path in pose_paths
                        if path.stem.casefold() not in DOMAIN_RESTRICTED_POSES
                        or path.stem.casefold() in allowed_domains
                    ),
                    None,
                )
            if chosen is None:
                raise ValueError(
                    "No story-safe mascot pose is available for this story"
                )
        selected.append(chosen)

    return selected


def _remove_corner_background(image: Image.Image, threshold: int = 48) -> Image.Image:
    image = image.convert("RGBA")
    width, height = image.size
    edge_points = []
    for x in range(0, width, 32):
        edge_points.extend(((x, 0), (x, height - 1)))
    for y in range(0, height, 32):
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


def _remove_standalone_background(image: Image.Image) -> Image.Image:
    rgb_image = image.convert("RGB")
    width, height = rgb_image.size
    ink_mask = (
        rgb_image.convert("L")
        .point(lambda pixel: 0 if pixel < 110 else 255)
        .filter(ImageFilter.MinFilter(3))
    )
    rgb_pixels = rgb_image.load()
    ink_pixels = ink_mask.load()
    flood_image = rgb_image.copy()
    flood_pixels = flood_image.load()

    for y in range(height):
        for x in range(width):
            if ink_pixels[x, y] == 0:
                flood_pixels[x, y] = (0, 0, 0)

    background_marker = (1, 0, 1)
    edge_points = []
    for x in range(0, width, 16):
        edge_points.extend(((x, 0), (x, height - 1)))
    for y in range(0, height, 16):
        edge_points.extend(((0, y), (width - 1, y)))

    for point in edge_points:
        red, green, blue = rgb_pixels[point]
        if red > 215 and green > 215 and blue > 215 and ink_pixels[point] != 0:
            ImageDraw.floodfill(
                flood_image, point, background_marker, thresh=28
            )

    alpha = Image.new("L", (width, height), 255)
    alpha_pixels = alpha.load()
    for y in range(height):
        for x in range(width):
            if flood_pixels[x, y] == background_marker:
                alpha_pixels[x, y] = 0

    result = rgb_image.convert("RGBA")
    result.putalpha(alpha)
    return result


def _extract_mascot_cutout(source_path: Path) -> Image.Image:
    with Image.open(source_path) as source:
        stem = source_path.stem.casefold()
        # Standalone mascot_*.png files are centered full-body sprites (skip the 52% left crop)
        if stem.startswith("mascot_"):
            source_rgba = source.convert("RGBA")
            if source_rgba.getchannel("A").getextrema()[0] < 255:
                image = source_rgba
            else:
                image = _remove_standalone_background(source)
        else:
            image_source = source.convert("RGB")
            is_magnifier = stem == "magnifier"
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


# ---- Story-Matched Visual Scene Prompts ----
def _clean_text(value: str) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]*>", " ", text)
    return " ".join(text.split())


def _dynamic_fallback_visuals(headline: str) -> tuple[str, str, str]:
    stop = {
        "a", "an", "the", "of", "in", "on", "to", "for", "with", "by", "at",
        "from", "as", "is", "are", "was", "were", "and", "or", "but", "how",
        "why", "what", "when", "where", "who", "says", "said", "day", "new",
    }
    keywords = [
        w.strip(".,:;!?()[]{}\"'")
        for w in headline.split()
        if len(w.strip(".,:;!?()[]{}\"'")) > 2
        and w.strip(".,:;!?()[]{}\"'").casefold() not in stop
    ]
    topic_phrase = " ".join(keywords[:4]) or "breaking news"
    prop = f"a giant glowing golden globe, a vintage press microphone, and symbolic props representing {topic_phrase}"
    setting = "a colorful modern broadcast studio and sunlit city skyline with trees and clear blue sky"
    closer = "Follow along as more details on this story emerge!"
    return prop, setting, closer


def _topic_info(headline: str, summary: str = "") -> tuple[str, str, str, str, str]:
    lowered = f"{headline} {summary}".casefold()
    best_topic = ""
    best_pose = ""
    best_prop = ""
    best_setting = ""
    best_closer = ""
    best_score = 0
    for topic_key, pose_name, words, prop, setting, closer in TOPIC_SCENES.values():
        score = sum(
            len(re.findall(r"\b" + re.escape(word) + r"s?\b", lowered))
            for word in words
        )
        if score > best_score:
            best_topic, best_pose, best_prop, best_setting, best_closer, best_score = (
                topic_key,
                pose_name,
                prop,
                setting,
                closer,
                score,
            )
    if best_score > 0:
        return best_topic, best_pose, best_prop, best_setting, best_closer

    prop, setting, closer = _dynamic_fallback_visuals(headline)
    return "general", "checkmark", prop, setting, closer


def _format_flux_scene(scene_core: str) -> str:
    return (
        f"Vibrant 2D editorial cartoon illustration of {scene_core}, "
        "clean scenic environment with soft depth and atmospheric lighting, "
        "such as a sunlit landscape, warm interior, or softly lit stage, "
        "balanced composition with details kept small in the middle or background, "
        "no oversized foreground subjects, NO foreground animals, birds, branches, crowds, or giant objects, "
        "bold clean black ink outlines, "
        "warm expressive Pixar-inspired colors, no people, no human faces, no portraits, "
        "no characters, no robots, no charts, no speech bubbles, no text, no signage, no letters"
    )


def _wrap_vibrant_scene_prompt(
    prop_description: str,
    panel_index: int,
    setting_description: str = "",
) -> str:
    base_setting = (
        setting_description
        or "a warm sunlit scenic park with lush trees, pathway, and clear blue sky"
    )
    if panel_index == 0:
        core = f"a wide establishing view of {base_setting} with {prop_description} on the lower-right side"
    elif panel_index == 1:
        core = f"a detailed close-up illustration of {prop_description} on the right side inside {base_setting}"
    elif panel_index == 2:
        core = f"dramatic spotlight angle of {prop_description} glowing on the right side inside {base_setting}"
    else:
        core = f"a warm golden-hour sunset scene of {base_setting} with {prop_description} on the right side"
    return _format_flux_scene(core)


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
    _, _, prop_desc, setting_desc, closer_bubble = _topic_info(headline, summary)
    hook = _clamp_complete_sentence(headline, max_words=11)
    core_fact = _clamp_complete_sentence(
        sentences[0] if sentences else headline,
        max_words=12,
    )
    impact_source = sentences[1] if len(sentences) > 1 else (sentences[0] if sentences else headline)
    key_impact = _clamp_complete_sentence(impact_source, max_words=12)
    footer_question = _clean_closing_question(headline)

    story_lines = (hook, core_fact, key_impact, closer_bubble)
    panel_two_footer = "KEY INSIGHT FROM THE STORY."

    return [
        Panel(
            dialogue=story_lines[index],
            prompt=_wrap_vibrant_scene_prompt(prop_desc, index, setting_desc),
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

    if has_word("avalanche", "landslide", "earthquake", "flood", "rescue", "safety"):
        return "HOW CAN WE IMPROVE MOUNTAIN ROAD SAFETY?"
    if has_word("film", "movie", "actor", "actress", "director", "sci-fi", "cinema", "a24"):
        return "ARE YOU EXCITED FOR THIS MOVIE?"
    if has_word("quote", "literature", "author", "book", "novel", "poem", "wisdom", "baldwin"):
        return "HOW DOES THIS QUOTE RESONATE WITH YOU?"
    if has_word("kindness", "compassion", "peace", "humanity", "harmony", "empathy", "community"):
        return "HOW CAN WE SPREAD MORE KINDNESS TODAY?"
    if has_word("tiger", "leopard", "elephant", "wildlife", "forest", "sanctuary"):
        return "HOW CAN WE PROTECT WILDLIFE SAFELY?"
    if has_word("singer", "concert", "music", "song", "album", "vocalist", "band"):
        return "WHO IS YOUR FAVORITE LIVE ARTIST?"
    if has_word("court", "judge", "ruling", "verdict", "property", "law"):
        return "HOW WOULD THIS RULING AFFECT YOU?"
    if has_word("ai", "tech", "phone", "apple", "google", "microsoft", "app", "gadget"):
        return "SHOULD AI HAVE STRICTER LIMITS?"
    if has_word("price", "tax", "rupee", "economy", "bank", "market", "cost"):
        return "HOW WILL THIS IMPACT YOUR WALLET?"
    if has_word("student", "exam", "college", "school", "university"):
        return "WHAT DO STUDENTS THINK ABOUT THIS?"
    if has_word("cricket", "ipl", "match", "olympic", "medal", "tournament"):
        return "CAN THEY KEEP THIS MOMENTUM GOING?"
    return "WHAT DO YOU THINK ABOUT THIS?"


def _generate_story_copy(
    headline: str,
    summary: str,
    account_id: Optional[str],
    api_token: Optional[str],
) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str], list[str]]]:
    if not (account_id and api_token):
        return None

    prompt = (
        "Turn this news story into a crisp 4-panel webcomic script.\n"
        "STRICT RULES:\n"
        "- 'panels': array of 4 complete sentences (6-11 words each):\n"
        "  1) Catchy conversational hook\n"
        "  2) Main fact in plain everyday words\n"
        "  3) Key detail or why it matters\n"
        "  4) Specific upbeat takeaway (NOT a question, generic lines avoided)\n"
        "- 'poses': array of 4 DISTINCT robot pose names chosen ONLY from this list that genuinely fit each panel's topic and mood:\n"
        "  ['mascot_pointing', 'mascot_thinking', 'mascot_shocked', 'mascot_excited', 'mascot_thumbsup', 'newspaper', 'newspaper_calm', 'magnifier', 'checkmark', 'closing_calm', 'health', 'law', 'money', 'school', 'sports', 'transport', 'warning', 'weather']\n"
        "  (Only pick 'sports', 'health', 'law', 'money', 'school', 'transport', 'warning', or 'weather' when the story is actually about that topic!)\n"
        "- 'scenes': array of 4 DIFFERENT concrete visual object/animal/setting descriptions (8-14 words each).\n"
        "  Use clean soft-depth scenic environments and atmospheric settings, such as sunlit landscapes, warm interiors, or stage lighting.\n"
        "  CRITICAL: NO foreground animals, birds, branches, crowds, or giant objects; scenes must contain zero people or human figures!\n"
        "- 'captions': array of 2 short uppercase footer strings (3-5 words each): [Panel 2 key fact label, Panel 4 reader question].\n"
        "- 'banner': punchy 4-6 word uppercase title.\n"
        "Return ONLY raw JSON with keys: panels, poses, scenes, captions, banner.\n"
        f"Title: {headline}\nSummary: {summary}"
    )

    try:
        response = requests.post(
            "https://api.cloudflare.com/client/v4/accounts/"
            f"{account_id}/ai/run/@cf/meta/llama-3.1-8b-instruct-fp8-fast",
            headers={"Authorization": f"Bearer {api_token}"},
            json={
                "messages": [
                    {
                        "role": "system",
                        "content": "You output only valid, complete JSON objects with no markdown or commentary.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": 750,
                "temperature": 0.35,
            },
            timeout=30,
        )
        response.raise_for_status()
        raw_response = response.json()["result"].get("response")
        parsed = _normalize_story_copy(_parse_story_json(raw_response), headline, summary)
        if parsed is None:
            print(f"Cloudflare Llama returned unexpected JSON shape: {str(raw_response)[:240]}", flush=True)
        return parsed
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


def _extract_string_item(item) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("text", "dialogue", "line", "scene", "description", "content", "pose"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _normalize_story_copy(
    payload: dict, headline: str, summary: str
) -> Optional[tuple[list[str], list[str], dict[int, str], Optional[str], list[str]]]:
    if not isinstance(payload, dict):
        return None
    raw_panels = payload.get("panels")
    if not isinstance(raw_panels, list) or len(raw_panels) < 4:
        return None

    extracted_panels = [_extract_string_item(item) for item in raw_panels[:4]]
    if any(not text for text in extracted_panels):
        return None

    panels = [_clamp_complete_sentence(item, max_words=13) for item in extracted_panels]

    raw_scenes = payload.get("scenes")
    scenes: list[str] = []
    for idx in range(4):
        scene_text = (
            _extract_string_item(raw_scenes[idx])
            if isinstance(raw_scenes, list) and len(raw_scenes) > idx
            else ""
        )
        if len(scene_text) > 5:
            scenes.append(_format_flux_scene(_clean_text(scene_text)))
        else:
            scenes.append("")

    raw_poses = payload.get("poses")
    poses: list[str] = []
    for idx in range(4):
        pose_text = (
            _extract_string_item(raw_poses[idx]).casefold()
            if isinstance(raw_poses, list) and len(raw_poses) > idx
            else ""
        )
        poses.append(pose_text if pose_text in KNOWN_MASCOT_NAMES else "")

    raw_captions = payload.get("captions")
    captions: dict[int, str] = {}
    first_cap = _extract_string_item(raw_captions[0]) if isinstance(raw_captions, list) and len(raw_captions) >= 1 else ""
    if first_cap:
        c1 = _clean_text(first_cap).upper()
        captions[1] = c1 if not panels[1].upper().startswith(c1[:12]) else "KEY INSIGHT FROM THE STORY."
    else:
        captions[1] = "KEY INSIGHT FROM THE STORY."

    second_cap = _extract_string_item(raw_captions[1]) if isinstance(raw_captions, list) and len(raw_captions) >= 2 else ""
    if second_cap:
        q = _clean_text(second_cap).upper()
        captions[3] = q if q != panels[3].upper() else _clean_closing_question(headline)
    else:
        captions[3] = _clean_closing_question(headline)

    raw_banner = payload.get("banner")
    banner = (
        _clean_text(raw_banner)
        if isinstance(raw_banner, str) and 2 <= len(raw_banner.split()) <= 8
        else _banner_title(headline)
    )
    return panels, scenes, captions, banner, poses


def _banner_title(headline: str) -> str:
    stop = {"a", "an", "the", "of", "in", "on", "to", "for", "says", "said", "joins", "next"}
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
    robot_on_right: bool = False,
) -> None:
    display_text = text.upper() if uppercase else text
    if robot_on_right:
        left, top = 16, 14
        right, bottom = left + 332, 138
        tail_start = (right - 74, bottom - 6)
        tail_end = (right - 30, bottom - 6)
        tail_tip = (
            PANEL_SIZE[0] - MASCOT_MOUTH[0] - 20,
            MASCOT_MOUTH[1] - 24,
        )
    else:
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
    max_width = PANEL_SIZE[0] - 56
    while draw.textbbox((0, 0), text, font=font)[2] > max_width and font_size > 11:
        font_size -= 1
        font = _bubbly_font(font_size, bold=True)

    bounds = draw.textbbox((0, 0), text, font=font)
    padding_x = 12
    padding_y = 7
    text_width = bounds[2] - bounds[0]
    text_height = bounds[3] - bounds[1]
    badge_width = text_width + padding_x * 2
    badge_height = text_height + padding_y * 2
    right = PANEL_SIZE[0] - 16
    bottom = PANEL_SIZE[1] - 12
    left = right - badge_width
    top = bottom - badge_height
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=12,
        fill="#FFFDF6",
        outline="#18202A",
        width=2,
    )
    draw.text(
        (left + padding_x - bounds[0], top + padding_y - bounds[1]),
        text,
        fill="#18202A",
        font=font,
    )


_draw_caption = _draw_footer_line


def _add_sticker_border(
    cutout: Image.Image, pad: int = 10, border_radius: int = 5
) -> Image.Image:
    cutout = cutout.convert("RGBA")
    padded = Image.new(
        "RGBA",
        (cutout.width + pad * 2, cutout.height + pad * 2),
        (0, 0, 0, 0),
    )
    padded.alpha_composite(cutout, (pad, pad))

    silhouette_alpha = (
        padded.getchannel("A")
        .filter(ImageFilter.MaxFilter(border_radius * 2 + 1))
        .filter(ImageFilter.GaussianBlur(0.6))
    )
    sticker = Image.new("RGBA", padded.size, "white")
    sticker.putalpha(silhouette_alpha)
    sticker.alpha_composite(padded)
    return sticker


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
        vibrant_bg = ImageEnhance.Color(fitted).enhance(1.22).convert("RGBA")

        shadow = Image.new("RGBA", PANEL_SIZE, (0, 0, 0, 0))
        ImageDraw.Draw(shadow).ellipse(
            (46, PANEL_SIZE[1] - 34, 256, PANEL_SIZE[1] - 8),
            fill=(24, 32, 42, 90),
        )
        vibrant_bg.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(10)))

        mascot_art = ImageOps.contain(
            mascots[index].convert("RGBA"),
            MASCOT_SIZE,
            method=Image.Resampling.LANCZOS,
        )
        sticker_pad = 10
        mascot = _add_sticker_border(mascot_art, pad=sticker_pad)
        robot_on_right = index % 2 == 1
        mascot_art_x = (
            PANEL_SIZE[0] - mascot_art.width - 14 if robot_on_right else 14
        )
        mascot_x = mascot_art_x - sticker_pad
        mascot_y = PANEL_SIZE[1] - mascot_art.height - 10 - sticker_pad
        mascot_pos = (mascot_x, mascot_y)
        vibrant_bg.alpha_composite(mascot, mascot_pos)

        panel_draw = ImageDraw.Draw(vibrant_bg)
        _draw_bubbly_speech_bubble(
            panel_draw,
            panels[index].dialogue,
            uppercase=(index != 0),
            robot_on_right=robot_on_right,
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