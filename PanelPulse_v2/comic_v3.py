"""Optional speech-bubble comic generator, separate from the existing v2 API."""
from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Union

from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parent
SCENE_ART_DIR = ROOT / "scene_art"
PANEL_MOODS = ("hook", "reveal", "context", "closing")
PANEL_SIZE = (800, 600)
GUTTER = 8

TOPIC_WORDS = {
    "health": ("health", "hospital", "doctor", "disease", "vaccine", "patient"),
    "weather": ("rain", "flood", "cyclone", "storm", "weather", "monsoon"),
    "school": ("school", "college", "exam", "student", "university", "education"),
    "law": ("court", "judge", "bail", "verdict", "ruling", "law"),
    "sports": ("cricket", "match", "tournament", "league", "goal", "medal"),
    "money": ("price", "rupee", "inflation", "economy", "tax", "bank", "debt", "budget", "market"),
    "warning": ("accident", "crash", "fire", "blast", "killed", "death", "earthquake"),
    "transport": ("flight", "train", "metro", "airport", "railway", "traffic"),
    "technology": ("technology", "tech", "software", "app", "computer", "robot", "artificial intelligence"),
}

TOPIC_SCENES = {
    "health": "health",
    "weather": "weather",
    "school": "school",
    "law": "law",
    "sports": "sports",
    "money": "money",
    "warning": "warning",
    "transport": "transport",
}

MOOD_VARIANTS = {
    "hook": ("tech_shock",),
    "reveal": ("tech_reveal",),
    "context": ("tech_compare",),
    "closing": ("happy_outro",),
}

MOOD_FALLBACKS = {
    "hook": ("newspaper", "newspaper_calm", "warning", "magnifier"),
    "reveal": ("magnifier", "newspaper", "newspaper_calm", "closing_calm"),
    "context": ("newspaper_calm", "magnifier", "newspaper", "closing_calm"),
    "closing": ("closing_calm", "checkmark", "magnifier", "newspaper"),
}

ALL_FALLBACKS = (
    "newspaper",
    "magnifier",
    "newspaper_calm",
    "closing_calm",
    "checkmark",
    "health",
    "weather",
    "money",
    "law",
    "sports",
    "school",
    "warning",
    "transport",
)

SCRIPT_PROVIDER = Callable[[str, str, str], Union[Mapping[str, object], str]]
EXPECTED_MOODS = list(PANEL_MOODS)


def _clean_text(value: Optional[str]) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]*>", " ", text)
    return " ".join(text.split())


def _sentences(text: str) -> List[str]:
    return [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+", text)
        if sentence.strip()
    ]


def _short_text(text: str, max_words: int) -> str:
    words = text.split()
    shortened = []
    for word in words[:max_words]:
        if len(word) > 24:
            word = word[:21] + "..."
        shortened.append(word)
    return " ".join(shortened).strip()


def _fallback_script(title: str, summary: str, content: str) -> Dict[str, object]:
    clean_title = _clean_text(title) or "Today's big story"
    clean_summary = _clean_text(summary)
    clean_content = _clean_text(content)
    story_sentences = []
    for sentence in _sentences(" ".join(part for part in (clean_summary, clean_content) if part)):
        if sentence.casefold() != clean_title.casefold() and sentence not in story_sentences:
            story_sentences.append(sentence)

    first_fact = story_sentences[0] if story_sentences else "The article has more details."
    second_fact = story_sentences[1] if len(story_sentences) > 1 else "The full story explains what happens next."
    date_or_stat = re.search(
        r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
        r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|"
        r"Dec(?:ember)?)\s+\d{1,2}(?:,\s*\d{4})?\b|"
        r"[$₹€£]?\d+(?:[,.]\d+)*(?:\.\d+)?\s?(?:%|percent|billion|million|"
        r"thousand|crore|lakh)?|\b(?:19|20)\d{2}\b",
        " ".join((clean_summary, clean_content)),
        flags=re.IGNORECASE,
    )
    stat_caption = _short_text(date_or_stat.group(0), 5).upper() if date_or_stat else "KEY UPDATE"

    return {
        "banner_title": _short_text(clean_title, 6).upper() or "NEWS IN FOUR PANELS",
        "panels": [
            {
                "bubble_text": "Whoa! " + _short_text(clean_title, 8),
                "mood": "hook",
            },
            {
                "bubble_text": "Here's the key: " + _short_text(first_fact, 6),
                "mood": "reveal",
                "bottom_caption": stat_caption,
            },
            {
                "bubble_text": "That matters because " + _short_text(second_fact, 6),
                "mood": "context",
            },
            {
                "bubble_text": "What do you think happens next?",
                "mood": "closing",
                "bottom_caption": "WHAT DO YOU THINK?",
            },
        ],
    }


def _validated_script(value: object) -> Optional[Dict[str, object]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, Mapping):
        return None

    banner = value.get("banner_title")
    panels = value.get("panels")
    if (
        not isinstance(banner, str)
        or not banner.strip()
        or len(banner.split()) > 6
        or len(banner) > 64
        or not isinstance(panels, list)
        or len(panels) != 4
    ):
        return None

    result_panels = []
    for index, panel in enumerate(panels):
        if not isinstance(panel, Mapping):
            return None
        bubble = panel.get("bubble_text")
        mood = panel.get("mood")
        if (
            not isinstance(bubble, str)
            or not bubble.strip()
            or len(bubble.split()) > 10
            or len(bubble) > 100
            or any(len(word) > 24 for word in bubble.split())
            or mood != EXPECTED_MOODS[index]
        ):
            return None

        result_panel = {"bubble_text": bubble.strip(), "mood": mood}
        caption = panel.get("bottom_caption")
        if caption is not None:
            if (
                index not in (1, 3)
                or not isinstance(caption, str)
                or not caption.strip()
                or len(caption.split()) > 5
                or len(caption) > 50
                or caption != caption.upper()
                or any(len(word) > 20 for word in caption.split())
            ):
                return None
            result_panel["bottom_caption"] = caption.strip()
        result_panels.append(result_panel)

    return {"banner_title": banner.strip().upper(), "panels": result_panels}


def generate_comic_script_v3(
    title: str,
    summary: str,
    content: str,
    script_provider: Optional[SCRIPT_PROVIDER] = None,
) -> Dict[str, object]:
    """Create a validated four-panel script, falling back to deterministic text."""
    fallback = _fallback_script(title, summary, content)
    if script_provider is None:
        return fallback
    try:
        candidate = script_provider(title, summary, content)
    except Exception:
        return fallback
    return _validated_script(candidate) or fallback


def _pick_topic(title: str, summary: str, content: str) -> str:
    text = " ".join((_clean_text(title), _clean_text(summary), _clean_text(content))).casefold()
    best_topic = "newspaper"
    best_score = 0
    for topic, words in TOPIC_WORDS.items():
        score = sum(len(re.findall(r"\b" + re.escape(word) + r"s?\b", text)) for word in words)
        if score > best_score:
            best_topic, best_score = topic, score
    return best_topic


def _existing_scene_path(scene_name: str) -> Optional[Path]:
    for extension in (".jpeg", ".jpg", ".png", ".webp"):
        candidate = SCENE_ART_DIR / (scene_name + extension)
        if os.path.exists(str(candidate)):
            return candidate
    return None


def select_scene_paths_v3(
    title: str,
    summary: str,
    content: str,
    script_data: Optional[Mapping[str, object]] = None,
) -> List[Path]:
    """Choose four distinct existing scene files, prioritizing topic and mood."""
    topic = _pick_topic(title, summary, content)
    topic_scene = TOPIC_SCENES.get(topic)
    panels = script_data.get("panels") if isinstance(script_data, Mapping) else None
    moods = []
    if isinstance(panels, list) and len(panels) == 4:
        moods = [
            panel.get("mood") if isinstance(panel, Mapping) else None
            for panel in panels
        ]
    if moods != EXPECTED_MOODS:
        moods = list(PANEL_MOODS)

    selected = []
    used = set()
    for mood in moods:
        candidates = list(MOOD_VARIANTS[mood])
        if topic_scene:
            candidates.append(topic_scene)
        candidates.extend(MOOD_FALLBACKS[mood])
        candidates.extend(ALL_FALLBACKS)
        chosen = None
        for name in candidates:
            path = _existing_scene_path(name)
            if path is not None and path not in used:
                chosen = path
                break
        if chosen is None:
            raise RuntimeError(
                "PanelPulse v3 needs four distinct readable scene files in scene_art."
            )
        selected.append(chosen)
        used.add(chosen)
    return selected


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = (
        ("arialbd.ttf", "DejaVuSans-Bold.ttf")
        if bold
        else ("arial.ttf", "DejaVuSans.ttf")
    )
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    return right - left


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> List[str]:
    lines = []
    line = ""
    for word in text.split():
        pieces = [word]
        if _text_width(draw, word, font) > max_width:
            pieces = []
            chunk = ""
            for character in word:
                if chunk and _text_width(draw, chunk + character, font) > max_width:
                    pieces.append(chunk)
                    chunk = character
                else:
                    chunk += character
            if chunk:
                pieces.append(chunk)
        for piece in pieces:
            candidate = (line + " " + piece).strip()
            if line and _text_width(draw, candidate, font) > max_width:
                lines.append(line)
                line = piece
            else:
                line = candidate
    if line:
        lines.append(line)
    return lines or [""]


def _fallback_panel(size: Sequence[int], index: int, mood: str) -> Image.Image:
    colors = ("#F7E8C8", "#E3F0E8", "#E4ECF7", "#F7E3E3")
    panel = Image.new("RGB", tuple(size), colors[index % len(colors)])
    draw = ImageDraw.Draw(panel)
    width, height = size
    cx, cy = int(width * 0.32), int(height * 0.62)
    radius = max(45, min(width, height) // 6)
    dark = "#263238"
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        fill="#B8C2CA",
        outline=dark,
        width=max(3, radius // 20),
    )
    draw.polygon(
        [
            (cx - radius // 2, cy - radius),
            (cx + radius // 2, cy - radius),
            (cx + radius, cy - radius // 2),
            (cx - radius, cy - radius // 2),
        ],
        fill="#F2C94C",
        outline=dark,
    )
    eye_y = cy - radius // 4
    for eye_x in (cx - radius // 2, cx + radius // 2):
        draw.ellipse(
            (eye_x - radius // 5, eye_y - radius // 5, eye_x + radius // 5, eye_y + radius // 5),
            fill="#FFFBEF",
            outline=dark,
            width=3,
        )
        draw.ellipse(
            (eye_x - radius // 14, eye_y - radius // 14, eye_x + radius // 14, eye_y + radius // 14),
            fill=dark,
        )
    mouth_y = cy + radius // 2
    if mood == "closing":
        draw.arc(
            (cx - radius // 3, mouth_y - radius // 5, cx + radius // 3, mouth_y + radius // 4),
            start=20,
            end=160,
            fill=dark,
            width=max(3, radius // 18),
        )
    else:
        draw.line(
            (cx - radius // 3, mouth_y, cx + radius // 3, mouth_y),
            fill=dark,
            width=max(3, radius // 18),
        )
    return panel


def _load_panel(path: object, size: Sequence[int], index: int, mood: str) -> Image.Image:
    try:
        if path is None or not os.path.exists(os.fspath(path)):
            return _fallback_panel(size, index, mood)
        with Image.open(os.fspath(path)) as source:
            return ImageOps.fit(
                source.convert("RGB"),
                tuple(size),
                method=Image.Resampling.LANCZOS,
            )
    except (OSError, ValueError, TypeError):
        return _fallback_panel(size, index, mood)


def _draw_speech_bubble(
    draw: ImageDraw.ImageDraw,
    text: str,
    mood: str,
    panel_origin: Sequence[int],
) -> None:
    x0, y0 = panel_origin
    width, height = PANEL_SIZE
    max_text_width = int(width * 0.43)
    chosen_font = _load_font(38, bold=True)
    lines = []
    for size in range(38, 21, -2):
        font = _load_font(size, bold=True)
        candidate_lines = _wrap_text(draw, text, font, max_text_width)
        bbox = draw.multiline_textbbox((0, 0), "\n".join(candidate_lines), font=font, spacing=4)
        if bbox[3] - bbox[1] <= int(height * 0.32):
            chosen_font, lines = font, candidate_lines
            break
    if not lines:
        lines = _wrap_text(draw, text, chosen_font, max_text_width)

    body = "\n".join(lines)
    text_box = draw.multiline_textbbox((0, 0), body, font=chosen_font, spacing=4)
    bubble_width = min(int(width * 0.48), max_text_width + 44)
    bubble_height = text_box[3] - text_box[1] + 36
    left = x0 + width - bubble_width - 24
    top = y0 + 22
    right = left + bubble_width
    bottom = top + bubble_height

    tail_base = left + int(bubble_width * 0.24)
    target_x = max(x0 + 32, tail_base - 88)
    target_y = min(y0 + height - 90, bottom + 112)
    draw.polygon(
        (
            (tail_base - 20, bottom - 4),
            (tail_base + 20, bottom - 4),
            (target_x, target_y),
        ),
        fill="white",
        outline="black",
    )
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=24,
        fill="white",
        outline="black",
        width=3,
    )
    draw.multiline_text(
        (left + 22, top + 16 - text_box[1]),
        body,
        font=chosen_font,
        fill="#172026",
        spacing=4,
    )


def _draw_bottom_caption(
    draw: ImageDraw.ImageDraw,
    text: str,
    panel_origin: Sequence[int],
) -> None:
    x0, y0 = panel_origin
    width, height = PANEL_SIZE
    label = _short_text(text.upper(), 5)
    font = _load_font(28, bold=True)
    while font.size > 16 and _text_width(draw, label, font) > int(width * 0.78):
        font = _load_font(font.size - 2, bold=True)
    bbox = draw.textbbox((0, 0), label, font=font, stroke_width=2)
    text_width, text_height = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(
        (
            x0 + width - text_width - 20,
            y0 + height - text_height - 18 - bbox[1],
        ),
        label,
        font=font,
        fill="white",
        stroke_width=2,
        stroke_fill="#172026",
    )


def render_comic_v3(
    script_data: Mapping[str, object],
    scene_paths: Sequence[object],
    output_path: Union[str, os.PathLike],
) -> Path:
    """Render a full-bleed, speech-bubble comic and save it to output_path."""
    normalized = _validated_script(script_data)
    if normalized is None:
        raise ValueError("script_data must contain a valid four-panel v3 script")
    panels = normalized["panels"]
    if not isinstance(scene_paths, Sequence) or isinstance(scene_paths, (str, bytes)):
        raise ValueError("scene_paths must contain four scene paths")
    if len(scene_paths) != 4:
        raise ValueError("scene_paths must contain exactly four scene paths")

    panel_width, panel_height = PANEL_SIZE
    canvas = Image.new(
        "RGB",
        (panel_width * 2 + GUTTER, panel_height * 2 + GUTTER),
        "white",
    )
    panel_origins = (
        (0, 0),
        (panel_width + GUTTER, 0),
        (0, panel_height + GUTTER),
        (panel_width + GUTTER, panel_height + GUTTER),
    )
    for index, (panel, scene_path, origin) in enumerate(zip(panels, scene_paths, panel_origins)):
        mood = panel["mood"]
        scene = _load_panel(scene_path, PANEL_SIZE, index, mood)
        canvas.paste(scene, origin)

    draw = ImageDraw.Draw(canvas)
    for index, (panel, origin) in enumerate(zip(panels, panel_origins)):
        _draw_speech_bubble(draw, panel["bubble_text"], panel["mood"], origin)
        caption = panel.get("bottom_caption")
        if caption and index in (1, 3):
            _draw_bottom_caption(draw, caption, origin)

    banner = normalized["banner_title"]
    banner_draw = ImageDraw.Draw(canvas)
    font = _load_font(38, bold=True)
    max_banner_width = canvas.width - 80
    while font.size > 18 and _text_width(banner_draw, banner, font) > max_banner_width - 48:
        font = _load_font(font.size - 2, bold=True)
    text_bbox = banner_draw.textbbox((0, 0), banner, font=font)
    text_width = text_bbox[2] - text_bbox[0]
    text_height = text_bbox[3] - text_bbox[1]
    pill_width = min(max_banner_width, text_width + 48)
    pill_height = text_height + 28
    center_x = canvas.width // 2
    center_y = panel_height + GUTTER // 2
    pill_box = (
        center_x - pill_width // 2,
        center_y - pill_height // 2,
        center_x + pill_width // 2,
        center_y + pill_height // 2,
    )
    banner_draw.rounded_rectangle(
        pill_box,
        radius=pill_height // 2,
        fill="white",
        outline="black",
        width=3,
    )
    banner_draw.text(
        (
            center_x - text_width // 2 - text_bbox[0],
            center_y - text_height // 2 - text_bbox[1],
        ),
        banner,
        font=font,
        fill="#172026",
    )

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(destination)
    return destination
