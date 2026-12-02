"""Offline tests for the optional Cloudflare/Pillow comic generator."""
from __future__ import annotations

import base64
import hashlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from PIL import Image, ImageDraw

if "--live" in sys.argv[1:]:
    from cf_comic_generator import run_live_preview

    raise SystemExit(run_live_preview())

with patch("dotenv.load_dotenv"):
    from cf_comic_generator import (
        API_URL,
        HEADER_HEIGHT,
        MARGIN,
        PANEL_SIZE,
        CloudflareComicGenerator,
        _banner_title,
        _build_panels,
        _draw_caption,
        _remove_corner_background,
    )


def _image_response(image_format="PNG"):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "#65B9ED").save(buffer, format=image_format)
    return {
        "success": True,
        "result": {"image": base64.b64encode(buffer.getvalue()).decode("ascii")},
    }


class CloudflareComicTests(unittest.TestCase):
    def setUp(self):
        self.environment_patch = patch.dict(
            os.environ,
            {"CLOUDFLARE_ACCOUNT_ID": "", "CLOUDFLARE_API_TOKEN": ""},
        )
        self.environment_patch.start()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.cache_dir = self.root / "generated_cache"
        self.art_dir = self.root / "scene_art"
        self.art_dir.mkdir()
        Image.new("RGB", PANEL_SIZE, "#F2C94C").save(self.art_dir / "newspaper.jpeg")
        Image.new("RGB", PANEL_SIZE, "#76C8EE").save(self.art_dir / "magnifier.jpeg")
        Image.new("RGB", PANEL_SIZE, "#8DCB78").save(self.art_dir / "closing_calm.jpeg")
        Image.new("RGB", PANEL_SIZE, "#F5AB78").save(
            self.art_dir / "newspaper_calm.jpeg"
        )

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
    def test_posts_supported_payload_and_reuses_all_story_images(self, post):
        response = Mock()
        response.json.return_value = _image_response()
        post.return_value = response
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

        self.assertEqual(post.call_count, 4)
        self.assertEqual(
            post.call_args_list[0].args[0],
            API_URL.format(account_id="account"),
        )
        self.assertEqual(
            set(post.call_args_list[0].kwargs["json"]),
            {"prompt", "steps"},
        )
        self.assertEqual(post.call_args_list[0].kwargs["json"]["steps"], 4)
        prompts = [
            call.kwargs["json"]["prompt"]
            for call in post.call_args_list
        ]
        self.assertEqual(len(set(prompts)), 4)
        self.assertIn("positioned on the lower-right side", prompts[0])
        self.assertIn("keep the left half open", prompts[0])
        self.assertIn("no speech bubbles", prompts[0])
        self.assertNotIn(
            "clear for a speech bubble",
            prompts[0],
        )
        for prompt in prompts:
            self.assertIn("strictly no robots", prompt)
            self.assertIn("no text", prompt)
            self.assertNotIn("robot reporter", prompt)
        self.assertEqual(
            post.call_args_list[0].kwargs["headers"]["Authorization"],
            "Bearer token",
        )
        self.assertTrue(first.used_image_provider)
        self.assertFalse(second.used_image_provider)
        self.assertEqual(first.image.size, (1264, 976))
        self.assertEqual(len(first.panels), 4)
        self.assertTrue(3 <= len(first.banner_title.split()) <= 5)
        panel_x = MARGIN
        panel_y = HEADER_HEIGHT + MARGIN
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
            [
                "background_1.png",
                "background_2.png",
                "background_3.png",
                "background_4.png",
            ],
        )
        self.assertEqual(
            len(list((self.cache_dir / "mascot_cutouts").glob("*.png"))),
            4,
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
        self.assertTrue(
            all(
                6 <= len(panel.dialogue.split()) <= 10
                and panel.dialogue.endswith((".", "!", "?"))
                for panel in panels
            )
        )
        self.assertTrue(
            3
            <= len(
                _banner_title("New battery design could speed electric car charging").split()
            )
            <= 5
        )
        self.assertEqual(
            _banner_title("New battery design could speed electric car charging"),
            "New Battery Design",
        )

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
            len(list((self.cache_dir / "mascot_cutouts").glob("*.png"))),
            4,
        )

    def test_caption_has_no_filled_badge(self):
        image = Image.new("RGB", PANEL_SIZE, "#65B9ED")
        _draw_caption(ImageDraw.Draw(image), 0, 0, "KEY FACT")

        self.assertEqual(image.getpixel((520, 375)), (101, 185, 237))


if __name__ == "__main__":
    unittest.main()
