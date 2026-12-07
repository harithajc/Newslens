"""Offline tests for the optional Cloudflare/Pillow comic generator."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from PIL import Image, ImageDraw, ImageFont, ImageOps

if "--live" in sys.argv[1:]:
    from cf_comic_generator import run_live_preview

    raise SystemExit(run_live_preview(force_refresh=True))

with patch("dotenv.load_dotenv"):
    from cf_comic_generator import (
        API_URL,
        CACHE_DIR,
        HEADER_HEIGHT,
        MARGIN,
        PANEL_SIZE,
        CloudflareComicGenerator,
        SCENE_ART_DIR,
        _banner_title,
        _build_panels,
        _draw_caption,
        _draw_local_background,
        _draw_studio_background,
        _draw_studio_content,
        _discover_scene_art_assets,
        _extract_mascot_cutout,
        _fill_magnifier_lens,
        _generate_story_copy,
        _mascot_source_paths,
        _metric_callout_text,
        _normalize_story_copy,
        _remove_corner_background,
        _story_caption,
        _topic_icon_path,
        _topic_scene,
        _wrap_text,
    )


def _image_response(image_format="PNG", color="#65B9ED"):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buffer, format=image_format)
    return {
        "success": True,
        "result": {"image": base64.b64encode(buffer.getvalue()).decode("ascii")},
    }


class CloudflareComicTests(unittest.TestCase):
    def setUp(self):
        self.environment_patch = patch.dict(
            os.environ,
            {
                "CLOUDFLARE_ACCOUNT_ID": "",
                "CLOUDFLARE_API_TOKEN": "",
                "GEMINI_API_KEY": "",
            },
        )
        self.environment_patch.start()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.cache_dir = self.root / "generated_cache"
        self.art_dir = self.root / "scene_art"
        self.art_dir.mkdir()
        for scene, color in zip(
            ("newspaper", "magnifier", "newspaper_calm", "closing_calm"),
            ("#F2C94C", "#76C8EE", "#8DCB78", "#F5AB78"),
        ):
            artwork = Image.new("RGB", PANEL_SIZE, "#F2E4C8")
            ImageDraw.Draw(artwork).ellipse(
                (35, 30, 300, 390),
                fill=color,
                outline="#202020",
                width=5,
            )
            artwork.save(self.art_dir / f"{scene}.jpeg")

    def tearDown(self):
        self.temp_dir.cleanup()
        self.environment_patch.stop()

    def _generator(self, account_id="account", api_token="token"):
        return CloudflareComicGenerator(
            cache_dir=self.cache_dir,
            scene_art_dir=self.art_dir,
            account_id=account_id,
            api_token=api_token,
        )

    @patch("cf_comic_generator.requests.post")
    def test_posts_supported_payload_and_reuses_two_story_backgrounds(self, post):
        generated_copy = {
            "panels": [
                "The city opens its new public library Monday.",
                "The library offers free reading rooms to everyone.",
                "Residents can visit the new library starting Monday.",
                "Would free reading rooms change how locals spend time?",
            ],
            "banner": "New Public Library",
            "captions": ["NEW PUBLIC LIBRARY", "FREE READING ROOMS"],
        }

        def respond(url, **kwargs):
            response = Mock()
            if "llama-3.1" in url:
                response.json.return_value = {
                    "result": {"response": generated_copy}
                }
            else:
                prompt = kwargs["json"]["prompt"]
                color = "#65B9ED" if "city street" in prompt else "#6C9F73"
                response.json.return_value = _image_response(color=color)
            return response

        post.side_effect = respond
        generator = self._generator()

        first = generator.generate(
            "story/42",
            "City opens a new public library",
            "The library opens on Monday. It will offer free reading rooms.",
        )
        second = generator.generate(
            "story/42",
            "City opens a new public library",
            "The library opens on Monday. It will offer free reading rooms.",
        )

        flux_calls = [
            call
            for call in post.call_args_list
            if "prompt" in call.kwargs.get("json", {})
        ]
        self.assertEqual(post.call_count, 3)
        self.assertEqual(len(flux_calls), 2)
        self.assertEqual(
            flux_calls[0].args[0],
            API_URL.format(account_id="account"),
        )
        self.assertEqual(
            set(flux_calls[0].kwargs["json"]),
            {"prompt", "steps"},
        )
        self.assertEqual(flux_calls[0].kwargs["json"]["steps"], 4)
        prompts = [
            call.kwargs["json"]["prompt"] for call in flux_calls
        ]
        self.assertEqual(len(set(prompts)), 2)
        self.assertEqual(prompts[0], first.panels[0].prompt)
        self.assertEqual(prompts[1], first.panels[3].prompt)
        self.assertNotEqual(prompts[0], prompts[1])
        self.assertIn("clear yellow sidewalk", prompts[0])
        self.assertIn("city-park landscape", prompts[1])
        self.assertIn(
            "empty 2D cel-shaded comic scenery background, architecture or "
            "landscape only, NO robots, NO people, NO characters, NO figures, "
            "NO text, NO signs, wide shot",
            prompts[0],
        )
        for prompt in prompts:
            self.assertIn("NO robots", prompt)
            self.assertIn("NO text", prompt)
            self.assertNotIn("robot", prompt.replace("NO robots", ""))
        self.assertEqual(
            flux_calls[0].kwargs["headers"]["Authorization"],
            "Bearer token",
        )
        self.assertTrue(first.used_image_provider)
        self.assertFalse(second.used_image_provider)
        self.assertEqual(first.image.size, (1264, 976))
        self.assertEqual(len(first.panels), 4)
        self.assertTrue(2 <= len(first.banner_title.split()) <= 4)
        panel_x = MARGIN
        panel_y = HEADER_HEIGHT + MARGIN
        panel_four_y = panel_y + PANEL_SIZE[1] + 16
        self.assertNotEqual(
            first.image.getpixel((panel_x + 550, panel_y + 200)),
            first.image.getpixel(
                (panel_x + PANEL_SIZE[0] + 16 + 550, panel_four_y + 200)
            ),
        )
        self.assertEqual(
            first.image.getpixel(
                (panel_x + PANEL_SIZE[0] + 16 + 350, panel_y + 340)
            ),
            first.image.getpixel(
                (panel_x + 350, panel_four_y + 340)
            ),
        )
        self.assertEqual(
            first.image.getpixel((panel_x + PANEL_SIZE[0] - 30, panel_y + 34)),
            (255, 255, 255),
        )
        second_panel_x = MARGIN + PANEL_SIZE[0] + 16
        self.assertEqual(
            first.image.getpixel(
                (second_panel_x + PANEL_SIZE[0] - 30, panel_y + 34)
            ),
            (255, 255, 255),
        )
        self.assertEqual(
            sorted(
                path.name
                for path in (
                    self.cache_dir / hashlib.sha256(b"story/42").hexdigest()
                ).iterdir()
            ),
            ["backgrounds", "story_copy.json"],
        )
        self.assertEqual(
            sorted(
                path.name
                for path in (
                    self.cache_dir
                    / hashlib.sha256(b"story/42").hexdigest()
                    / "backgrounds"
                ).iterdir()
            ),
            ["scene_0.png", "scene_1.png"],
        )
        self.assertEqual(
            len(list((self.cache_dir / "mascot_cutouts").glob("*_clean.png"))),
            4,
        )
        self.assertEqual(first.panels[0].dialogue, generated_copy["panels"][0])
        self.assertEqual(first.panels[1].caption, generated_copy["captions"][0])
        self.assertEqual(first.panels[3].dialogue, generated_copy["panels"][3])
        self.assertTrue(first.panels[3].dialogue.endswith("?"))
        self.assertEqual(first.panels[3].caption, generated_copy["captions"][1])
        self.assertEqual(first.banner_title, generated_copy["banner"])

    @patch("cf_comic_generator.requests.post")
    def test_story_copy_parser_accepts_fenced_json_and_trims_long_panels(self, post):
        long_panel = (
            "The prototype reached a remarkable eighty percent charge "
            "in just twelve minutes during testing."
        )
        raw_response = (
            "Here is the comic:\n```json\n"
            + json.dumps(
                {
                    "panels": [
                        long_panel,
                        "Core fact without punctuation",
                        "Key metric is 12 minutes.",
                        "What would faster charging mean for you?",
                    ],
                    "banner": "Battery Charging Test",
                    "captions": ["BATTERY CHARGE TEST", "READ MORE"],
                }
            )
            + "\n```\n"
        )
        response = Mock()
        response.json.return_value = {"result": {"response": raw_response}}
        post.return_value = response

        story_copy = _generate_story_copy(
            "Battery reaches 80 percent in 12 minutes",
            "The prototype was tested in a laboratory.",
            "account",
            "token",
        )

        self.assertIsNotNone(story_copy)
        panels, captions, banner = story_copy
        self.assertEqual(panels[0], long_panel)
        self.assertTrue(panels[0].endswith("."))
        self.assertEqual(panels[1], "Core fact without punctuation.")
        self.assertEqual(banner, "Battery Charging Test")
        self.assertTrue(2 <= len(captions[3].split()) <= 4)
        self.assertEqual(captions[3], captions[3].upper())
        self.assertIn("BATTERY", captions[3])
        self.assertNotIn("READ MORE", captions[3])
        self.assertIn(
            "6 to 10 words",
            post.call_args.kwargs["json"]["messages"][1]["content"],
        )

    @patch("cf_comic_generator.requests.post")
    def test_missing_credentials_reports_setting_and_uses_local_art(self, post):
        output = StringIO()
        with redirect_stdout(output):
            result = self._generator(account_id="", api_token="").generate(
                "local-story",
                "Rain delays city traffic",
                "Heavy rain fell overnight.",
            )

        post.assert_not_called()
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", output.getvalue())
        self.assertFalse(result.used_image_provider)
        self.assertEqual(result.image.size, (1264, 976))

    def test_force_refresh_regenerates_backgrounds_and_mascot_cutouts(self):
        response = Mock()
        response.json.return_value = _image_response()
        fresh_cutout = Image.new("RGBA", (16, 16), (20, 40, 60, 255))

        with patch(
            "cf_comic_generator.requests.post", return_value=response
        ) as post:
            with patch(
                "cf_comic_generator._generate_story_copy",
                return_value=None,
            ) as generate_copy:
                with patch(
                    "cf_comic_generator._extract_mascot_cutout",
                    return_value=fresh_cutout,
                ) as extract_cutout:
                    generator = self._generator()
                    first = generator.generate(
                        "refresh-story",
                        "City opens a new public library",
                        "The library opens on Monday.",
                    )
                    refreshed = generator.generate(
                        "refresh-story",
                        "City opens a new public library",
                        "The library opens on Monday.",
                        force_refresh=True,
                    )

        self.assertTrue(first.used_image_provider)
        self.assertTrue(refreshed.used_image_provider)
        self.assertEqual(post.call_count, 4)
        self.assertEqual(generate_copy.call_count, 2)
        self.assertEqual(extract_cutout.call_count, 8)

    @patch("cf_comic_generator.requests.post")
    def test_quota_or_provider_error_falls_back_to_local_art(self, post):
        post.side_effect = requests.RequestException("quota exceeded")
        result = self._generator().generate(
            "quota-story", "Schools close after heavy rain", "Rain is expected today."
        )

        self.assertFalse(result.used_image_provider)
        self.assertEqual(result.image.size, (1264, 976))

    @patch("cf_comic_generator.requests.post")
    def test_http_error_prints_status_and_cloudflare_message(self, post):
        error_body = (
            '{"success":false,"errors":[{"code":1000,'
            '"message":"Invalid image request"}]}'
        )
        response = Mock()
        response.status_code = 400
        response.text = error_body
        response.json.return_value = {
            "success": False,
            "errors": [{"code": 1000, "message": "Invalid image request"}],
        }
        response.raise_for_status.side_effect = requests.HTTPError(
            "bad request", response=response
        )
        post.return_value = response
        output = StringIO()

        with redirect_stdout(output):
            image = self._generator()._cloudflare_image("test prompt")

        self.assertIsNone(image)
        self.assertIn("HTTP 400", output.getvalue())
        self.assertIn(error_body, output.getvalue())

    def test_dialogue_and_banner_keep_complete_short_phrases(self):
        panels = _build_panels(
            "New battery design could speed electric car charging",
            (
                "Researchers tested a new battery design in a laboratory. "
                "The prototype reached an 80 percent charge in 12 minutes. "
                "Further testing is planned before commercial use."
            ),
        )

        self.assertEqual(
            panels[1].dialogue,
            "Researchers tested a new battery design in a laboratory.",
        )
        self.assertIn("battery", panels[0].dialogue.casefold())
        self.assertIn("80 percent", panels[2].dialogue.casefold())
        self.assertIn("12 minutes", panels[2].dialogue.casefold())
        self.assertTrue(panels[3].dialogue.endswith("?"))
        self.assertIn("electric car charging", panels[3].dialogue.casefold())
        self.assertTrue(panels[3].caption.isupper())
        self.assertIn("BATTERY", panels[3].caption)
        self.assertTrue(2 <= len(panels[1].caption.split()) <= 4)
        self.assertTrue(2 <= len(panels[3].caption.split()) <= 3)
        self.assertNotEqual(
            panels[3].caption.split(),
            panels[3].dialogue.split()[:3],
        )
        self.assertTrue(
            all(
                6 <= len(panel.dialogue.split()) <= 10
                and panel.dialogue.endswith((".", "!", "?"))
                for panel in panels
            )
        )
        self.assertTrue(
            2
            <= len(
                _banner_title("New battery design could speed electric car charging").split()
            )
            <= 4
        )
        self.assertEqual(
            _banner_title("New battery design could speed electric car charging"),
            "New Battery Design",
        )

    def test_long_panel_three_bubble_and_olympic_badge_stay_compact(self):
        headline = "When Abhinav Bindra speaks of India hosting the 2036 Olympics"
        summary = (
            "TOISA 2026 reports India is considering a bid to host the 2036 Olympics. "
            "Speaking Timesofindia Com TOISA says the country must demonstrate "
            "readiness through reforms, long-term planning, and athlete support "
            "before the next bidding cycle."
        )

        panels = _build_panels(headline, summary)
        badge = _metric_callout_text(headline, summary)

        self.assertLessEqual(len(panels[2].dialogue), 95)
        self.assertTrue(panels[2].dialogue.endswith((".", "!", "?")))
        self.assertEqual(badge, "2036 OLYMPICS")
        self.assertNotIn("TIMESOFINDIA", badge)
        self.assertTrue(2 <= len(panels[1].caption.split()) <= 3)
        self.assertTrue(2 <= len(panels[3].caption.split()) <= 3)
        self.assertNotEqual(panels[1].caption, panels[3].caption)
        self.assertEqual(panels[3].dialogue, "Could India host the Olympics in 2036?")

    def test_generated_panel_three_caption_and_question_are_normalized(self):
        headline = "When Abhinav Bindra speaks of India hosting the 2036 Olympics"
        summary = "TOISA 2026 reports India is considering a bid to host the 2036 Olympics."
        payload = {
            "panels": [
                "The story opens with a new Olympic proposal.",
                "Abhinav Bindra believes Olympic reforms can help.",
                (
                    "India must begin speaking timesofindia com TOISA about "
                    "planning several new venues for the future."
                ),
                "What do you think about when Abhinav Bindra?",
            ],
            "captions": [
                "ABHINAV BINDRA BELIEVES OLYMPIC",
                "OLYMPIC GAMES WILL",
            ],
        }

        normalized = _normalize_story_copy(payload, headline, summary)

        self.assertIsNotNone(normalized)
        panels, captions, _ = normalized
        self.assertLessEqual(len(panels[2]), 95)
        self.assertEqual(panels[3], "Could India host the Olympics in 2036?")
        self.assertEqual(captions[1], "OLYMPIC HOSTING")
        self.assertEqual(captions[3], "2036 OLYMPICS")

    def test_metric_badge_extracts_stats_without_copying_surrounding_text(self):
        self.assertEqual(
            _metric_callout_text("A faster charge", "The battery reached 80% faster."),
            "80% FASTER",
        )
        self.assertEqual(
            _metric_callout_text("Shooter wins gold", "She earned her 1st gold medal."),
            "1ST GOLD",
        )

    def test_long_generated_labels_fall_back_without_truncating(self):
        headline = "New battery design could speed electric car charging"
        summary = "The prototype reached 80 percent charge in 12 minutes."
        payload = {
            "panels": [
                "Researchers tested a new battery design today.",
                "The prototype reached an 80 percent charge in 12 minutes.",
                "Testing continues before a commercial launch.",
                "Would faster charging change your next car choice?",
            ],
            "banner": "New electric battery prototype enters testing soon",
            "captions": [
                "Researchers tested the new battery prototype today",
                "MASS PRODUCTION NEXT?",
            ],
        }

        normalized = _normalize_story_copy(payload, headline, summary)

        self.assertIsNotNone(normalized)
        panels, captions, banner = normalized
        self.assertIsNone(banner)
        self.assertEqual(panels[1], payload["panels"][1])
        self.assertTrue(2 <= len(captions[1].split()) <= 4)
        self.assertEqual(captions[3], "MASS PRODUCTION NEXT?")
        self.assertEqual(_banner_title(headline), "New Battery Design")

    def test_panel_four_caption_does_not_repeat_question_prefix(self):
        headline = "New battery design could speed electric car charging"
        summary = "The prototype reached 80 percent charge in 12 minutes."
        payload = {
            "panels": [
                "Researchers tested a new battery design today.",
                "The prototype reached an 80 percent charge in 12 minutes.",
                "Testing continues before a commercial launch.",
                "Would faster charging change your next car choice?",
            ],
            "banner": "New Battery Design",
            "captions": ["PROTOTYPE REACHED 80%", "WOULD FASTER CHARGING"],
        }

        normalized = _normalize_story_copy(payload, headline, summary)

        self.assertIsNotNone(normalized)
        panels, captions, _ = normalized
        self.assertNotEqual(captions[3], "WOULD FASTER CHARGING")
        self.assertTrue(2 <= len(captions[3].split()) <= 3)
        self.assertNotEqual(captions[3].split(), panels[3].split()[:3])

    @patch("cf_comic_generator.requests.post")
    def test_decodes_jpeg_image_response(self, post):
        response = Mock()
        response.json.return_value = _image_response("JPEG")
        post.return_value = response

        image = self._generator()._cloudflare_image("jpeg test")

        self.assertIsNotNone(image)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (64, 64))

    def test_corner_background_removal_preserves_cream_inside_ink_outline(self):
        source = Image.new("RGB", (120, 120), "#F2E4C8")
        draw = ImageDraw.Draw(source)
        draw.ellipse((22, 18, 98, 102), fill="#202020")
        draw.ellipse((30, 26, 90, 94), fill="#FFF2D6")

        cutout = _remove_corner_background(source)

        self.assertEqual(cutout.getpixel((0, 0))[3], 0)
        self.assertEqual(cutout.getpixel((60, 60))[:3], (255, 242, 214))
        self.assertEqual(cutout.getpixel((60, 60))[3], 255)
        self.assertEqual(cutout.getpixel((22, 60))[:3], (32, 32, 32))

    def test_mascot_crop_excludes_detached_right_side_props_before_removal(self):
        source = Image.new("RGB", (120, 80), "#F2E4C8")
        draw = ImageDraw.Draw(source)
        draw.ellipse((8, 10, 48, 68), fill="#202020")
        draw.ellipse((14, 16, 42, 62), fill="#FFF2D6")
        draw.rectangle((82, 20, 108, 48), fill="#E84B4B")
        source_path = self.art_dir / "robot_with_prop.png"
        source.save(source_path)

        from cf_comic_generator import _extract_mascot_cutout

        cutout = _extract_mascot_cutout(source_path)

        self.assertLessEqual(cutout.width, int(120 * 0.54))
        self.assertNotIn((232, 75, 75), [pixel[:3] for pixel in cutout.getdata()])
        self.assertIsNotNone(cutout.getchannel("A").getbbox())

    def test_transparent_mascot_cutouts_are_cached(self):
        generator = self._generator()
        first = generator._load_mascot_cutouts()

        with patch(
            "cf_comic_generator._extract_mascot_cutout",
            side_effect=AssertionError("cached cutout should be reused"),
        ):
            second = generator._load_mascot_cutouts()

        self.assertEqual(len(first), 4)
        self.assertEqual(len(second), 4)
        self.assertEqual(
            len(
                list(
                    (self.cache_dir / "mascot_cutouts").glob(
                        "*_artwork_clean.png"
                    )
                )
            ),
            4,
        )

    def test_pose_artwork_takes_priority_and_rotates_across_panels(self):
        pose_dir = self.root / "pose_art"
        pose_dir.mkdir()
        pose_colors = ("#E84B4B", "#287FC1")
        for name, color in zip(("pose_a.png", "pose_b.png"), pose_colors):
            artwork = Image.new("RGB", PANEL_SIZE, "#F2E4C8")
            ImageDraw.Draw(artwork).ellipse(
                (35, 30, 300, 390),
                fill=color,
                outline="#202020",
                width=5,
            )
            artwork.save(pose_dir / name)
        fallback_artwork = Image.new("RGB", PANEL_SIZE, "#F2E4C8")
        ImageDraw.Draw(fallback_artwork).ellipse(
            (35, 30, 300, 390),
            fill="#51A875",
            outline="#202020",
            width=5,
        )
        fallback_artwork.save(pose_dir / "newspaper.jpeg")

        generator = CloudflareComicGenerator(
            cache_dir=self.cache_dir,
            scene_art_dir=pose_dir,
            account_id="",
            api_token="",
        )
        cutouts = generator._load_mascot_cutouts()
        center_colors = [
            cutout.getpixel((cutout.width // 2, cutout.height // 2))[:3]
            for cutout in cutouts
        ]

        self.assertEqual(
            center_colors,
            [(232, 75, 75), (40, 127, 193), (232, 75, 75), (40, 127, 193)],
        )
        cached_names = {
            path.name for path in (self.cache_dir / "mascot_cutouts").glob("*.png")
        }
        self.assertEqual(len(cached_names), 2)
        self.assertTrue(all(name.startswith("pose_") for name in cached_names))
        self.assertTrue(all(name.endswith("_artwork_clean.png") for name in cached_names))

    def test_recursive_asset_index_finds_all_supplied_packs(self):
        assets = _discover_scene_art_assets(SCENE_ART_DIR)
        relative_mascots = {
            path.relative_to(SCENE_ART_DIR).as_posix()
            for path in assets.mascot_poses
        }
        source_poses = _mascot_source_paths(
            SCENE_ART_DIR,
            "Health services expand",
            "The hospital will add new clinics.",
            assets,
        )

        self.assertTrue(
            {
                "checkmark.jpeg",
                "closing_calm.jpeg",
                "health.jpeg",
                "newspaper.jpeg",
                "magnifier.jpeg",
            }.issubset(relative_mascots)
        )
        self.assertEqual(
            [path.stem for path in source_poses],
            ["newspaper", "magnifier", "health", "closing_calm"],
        )
        self.assertTrue(
            any("Kenny_bg/Retina" in path.as_posix() for path in assets.backgrounds)
        )
        self.assertIn("Retina", assets.backgrounds[0].parts)
        self.assertIn("Double", assets.ui_badges[0].parts)
        self.assertTrue(
            any(
                path.name == "button_rectangle_depth_gloss.png"
                and "Double" in path.parts
                for path in assets.ui_badges
            )
        )
        self.assertTrue(
            any(path.name == "Kenney Future Narrow.ttf" for path in assets.fonts)
        )
        self.assertTrue(
            any(
                path.parent.name == "Academic Growth And Learning Tools Icons Collection"
                and path.suffix.casefold() == ".svg"
                for path in assets.topic_icons
            )
        )
        self.assertEqual(CACHE_DIR, SCENE_ART_DIR.parent / "cache")

    def test_topic_icon_selection_matches_filename_keywords(self):
        assets = _discover_scene_art_assets(SCENE_ART_DIR)

        icon = _topic_icon_path(
            assets,
            "Schools add new learning resources",
            "Students will receive new textbooks.",
        )

        self.assertIsNotNone(icon)
        self.assertIn("school", icon.name.casefold())

    def test_metric_badge_uses_discovered_double_kenney_sprite(self):
        assets = _discover_scene_art_assets(SCENE_ART_DIR)
        badge_path = next(
            path
            for path in assets.ui_badges
            if path.stem == "button_rectangle_depth_gloss"
            and "Double" in path.parts
        )
        panel = Image.new("RGBA", PANEL_SIZE, "#65B9ED")
        with Image.open(badge_path) as source:
            expected_badge = ImageOps.fit(
                source.convert("RGBA"),
                (200, 122),
                method=Image.Resampling.LANCZOS,
            )

        _draw_studio_content(
            panel,
            2,
            "Battery reaches 80 percent in 12 minutes",
            "The prototype reached 80 percent charge in 12 minutes.",
            assets,
        )

        self.assertEqual(panel.getpixel((390, 175)), expected_badge.getpixel((12, 15)))

    def test_metric_badge_uses_bold_comic_font_and_keeps_currency_symbol(self):
        assets = _discover_scene_art_assets(SCENE_ART_DIR)
        panel = Image.new("RGBA", PANEL_SIZE, "#65B9ED")

        with patch(
            "cf_comic_generator._font",
            return_value=ImageFont.load_default(),
        ) as make_font:
            _draw_studio_content(
                panel,
                2,
                "Grant funds new school program",
                "A $5.2 million grant supports 40 percent of schools.",
                assets,
            )

        self.assertEqual(
            _story_caption("Prices rise $5.2 million."),
            "PRICES RISE $5.2 MILLION",
        )
        self.assertIn(
            "$5.2",
            _metric_callout_text(
                "Grant funds new school program",
                "A $5.2 million grant supports 40 percent of schools.",
            ),
        )
        self.assertTrue(make_font.call_args_list)
        self.assertTrue(
            all(
                call.kwargs.get("bold") is True and "asset_fonts" not in call.kwargs
                for call in make_font.call_args_list
            )
        )
        self.assertEqual(make_font.call_args_list[0].args[0], 24)

    def test_magnifier_cutout_fills_lens_with_sky_blue(self):
        lens = Image.new("RGB", (1264, 848), "white")
        _fill_magnifier_lens(lens)
        self.assertEqual(lens.getpixel((610, 380)), (227, 246, 255))

        cutout = _extract_mascot_cutout(SCENE_ART_DIR / "magnifier.jpeg")
        colors = {
            color
            for _, color in cutout.getcolors(
                maxcolors=cutout.width * cutout.height
            )
        }
        self.assertIn((227, 246, 255, 255), colors)

    def test_missing_scene_art_fails_instead_of_drawing_a_robot(self):
        empty_art_dir = self.root / "empty_scene_art"
        empty_art_dir.mkdir()
        generator = CloudflareComicGenerator(
            cache_dir=self.cache_dir,
            scene_art_dir=empty_art_dir,
            account_id="",
            api_token="",
        )

        with self.assertRaises(FileNotFoundError):
            generator._load_mascot_cutouts()

    def test_local_backgrounds_use_discovered_scenery_and_studio_overlays(self):
        background_dir = self.art_dir / "Kenny_bg" / "Backgrounds"
        background_dir.mkdir(parents=True)
        Image.new("RGB", (240, 160), "#65B9ED").save(
            background_dir / "backgroundEmpty.png"
        )
        Image.new("RGB", (240, 160), "#51A875").save(
            background_dir / "backgroundColorGrass.png"
        )
        city = _draw_local_background(0, self.art_dir)
        landscape = _draw_local_background(3, self.art_dir)
        studio = _draw_studio_background()
        panel_two = studio.convert("RGBA")
        panel_three = _draw_studio_background().convert("RGBA")
        headline = "New battery design could speed electric car charging"
        summary = "The prototype reached 80 percent charge in 12 minutes."
        _draw_studio_content(panel_two, 1, headline, summary, _discover_scene_art_assets(self.art_dir))
        _draw_studio_content(panel_three, 2, headline, summary, _discover_scene_art_assets(self.art_dir))

        self.assertEqual(city.getpixel((20, 20)), (101, 185, 237))
        self.assertEqual(landscape.getpixel((20, 20)), (81, 168, 117))
        self.assertNotEqual(studio.getpixel((300, 180)), (249, 217, 92))
        self.assertEqual(
            panel_two.getpixel((350, 340)),
            panel_three.getpixel((350, 340)),
        )
        self.assertNotEqual(
            panel_two.getpixel((440, 210)),
            panel_three.getpixel((440, 210)),
        )
        self.assertEqual(_metric_callout_text(headline, summary), "80% IN 12 MINUTES")

    def test_battery_story_gets_a_clean_battery_prop(self):
        headline = "New battery design could speed electric car charging"

        self.assertEqual(_topic_scene(headline), "battery")
        background = _draw_studio_background().convert("RGBA")
        _draw_studio_content(background, 1, headline, "")
        self.assertNotEqual(background.getpixel((440, 210))[:3], (249, 217, 92))

    def test_caption_has_no_filled_badge(self):
        image = Image.new("RGB", PANEL_SIZE, "#65B9ED")
        _draw_caption(ImageDraw.Draw(image), 0, 0, "80 PERCENT CHARGE")

        self.assertEqual(image.getpixel((520, 375)), (101, 185, 237))

    def test_long_caption_wraps_inside_panel(self):
        image = Image.new("RGB", PANEL_SIZE, "#65B9ED")
        rendered_lines = []
        caption = (
            "INTERNATIONALIZATION INTERNATIONALIZATION INTERNATIONALIZATION "
            "INTERNATIONALIZATION INTERNATIONALIZATION"
        )

        def capture_wrapped_lines(draw, text, font, max_width):
            lines = _wrap_text(draw, text, font, max_width)
            rendered_lines.append(lines)
            return lines

        with patch(
            "cf_comic_generator._wrap_text",
            side_effect=capture_wrapped_lines,
        ):
            _draw_caption(
                ImageDraw.Draw(image),
                0,
                0,
                caption,
            )

        self.assertGreater(len(rendered_lines[0]), 1)
        self.assertEqual(" ".join(rendered_lines[0]), caption)

    def test_offline_copy_uses_story_facts_for_all_dialogues_and_captions(self):
        panels = _build_panels(
            "New battery design speeds electric car charging",
            (
                "The prototype reached an 80 percent charge in 12 minutes. "
                "Researchers will test the battery before commercial use."
            ),
        )

        self.assertEqual(len(panels), 4)
        self.assertTrue(
            all(
                6 <= len(panel.dialogue.split()) <= 10
                and panel.dialogue.endswith((".", "!", "?"))
                for panel in panels
            )
        )
        self.assertNotIn("latest development", " ".join(p.dialogue for p in panels))
        self.assertNotIn("full story", " ".join(p.dialogue for p in panels))
        self.assertEqual(
            panels[1].dialogue,
            "The prototype reached an 80 percent charge in 12 minutes.",
        )
        self.assertIn("PROTOTYPE", panels[1].caption)
        self.assertIn("BATTERY", panels[3].caption)
        self.assertTrue(2 <= len(panels[3].caption.split()) <= 3)
        self.assertNotEqual(
            panels[3].caption.split(),
            panels[3].dialogue.split()[:3],
        )
        self.assertTrue(panels[3].dialogue.endswith("?"))

    def test_panel_four_asks_a_story_specific_question_without_a_milestone(self):
        panels = _build_panels(
            "New battery design could speed electric car charging",
            (
                "Researchers tested a battery design in a laboratory. "
                "The prototype reached 80 percent charge in 12 minutes."
            ),
        )

        self.assertTrue(panels[3].dialogue.endswith("?"))
        self.assertIn("charging", panels[3].dialogue.casefold())
        self.assertTrue(panels[3].caption.isupper())


if __name__ == "__main__":
    unittest.main()
