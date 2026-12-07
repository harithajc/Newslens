from contextlib import redirect_stdout
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.responses import FileResponse
from PIL import Image

from APP.backend import database
from APP.backend import fetch_news, main
from APP.backend.story_text import clean_story_text, is_comic_available
from PanelPulse_v2 import comic


EDITORIAL_SCRIPT = {
    "banner_title": "LIBRARY OPENING",
    "panels": [
        {"bubble_text": "The library opens this week.", "mood": "hook"},
        {
            "bubble_text": "Visitors can use its reading rooms.",
            "mood": "reveal",
            "bottom_caption": "READING ROOMS",
        },
        {"bubble_text": "The city expects more local readers.", "mood": "context"},
        {
            "bubble_text": "What could the library change for residents?",
            "mood": "closing",
            "bottom_caption": "COMMUNITY ACCESS",
        },
    ],
}


def _save_editorial_test_image(_script, _scenes, output_path):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), "#F9D95C").save(output_path, format="PNG")
    return output_path


class StoryFeatureTests(unittest.TestCase):
    def test_root_serves_the_demo_html_file(self):
        response = main.root()

        self.assertIsInstance(response, FileResponse)
        self.assertEqual(
            Path(response.path),
            Path(main.__file__).with_name("newslens_demo.html"),
        )
        self.assertEqual(response.media_type, "text/html")

    def test_manual_comic_request_accepts_a_style(self):
        request = main.ComicRequest(
            headline="A library opens",
            style="editorial",
        )
        response = main.V2ComicResponse(
            comic_url="/comics/editorial.png",
            used_image_provider=False,
            panels=[],
            sensitive=False,
            style="editorial",
        )

        with patch.object(main, "_render_v2_comic", return_value=response) as render:
            result = main.create_comic_v2(request)

        self.assertEqual(request.style, "editorial")
        self.assertEqual(result.style, "editorial")
        self.assertEqual(render.call_args.args[3], "editorial")

    def test_story_text_is_unescaped_stripped_and_collapsed(self):
        self.assertEqual(
            clean_story_text("  &lt;p&gt;J&amp;K  &lt;/p&gt;  <b>News</b> "),
            "J&K News",
        )

    def test_comic_availability_uses_length_and_normalized_title(self):
        self.assertFalse(is_comic_available("Same, title!", "same title"))
        self.assertFalse(is_comic_available("Headline", "x" * 39))
        self.assertTrue(is_comic_available("Headline", "x" * 40))

    def test_fetch_cleans_text_without_changing_link_id(self):
        link = "https://example.com/story"
        entry = {
            "link": link,
            "title": "J&amp;K &lt;b&gt;news&lt;/b&gt;",
            "summary": "<p>  A  clean summary &amp; more. </p>",
        }
        with patch.object(
            fetch_news.feedparser,
            "parse",
            return_value=SimpleNamespace(entries=[entry]),
        ):
            story = fetch_news.fetch_headlines(limit=1)[0]

        self.assertEqual(story["title"], "J&K news")
        self.assertEqual(story["summary"], "A clean summary & more.")
        self.assertEqual(story["id"], hashlib.md5(link.encode()).hexdigest()[:10])

    def test_fetch_all_feeds_deduplicates_links_and_keeps_feed_section(self):
        repeated_link = "https://example.com/repeated"
        unique_link = "https://example.com/unique"
        india_entry = {"link": repeated_link, "title": "India story"}
        world_entry = {"link": repeated_link, "title": "Same story"}
        business_entry = {"link": unique_link, "title": "Business story"}
        feeds = {
            "India": "india-url",
            "World": "world-url",
            "Business": "business-url",
        }
        parsed_feeds = [
            SimpleNamespace(entries=[india_entry]),
            SimpleNamespace(entries=[world_entry]),
            SimpleNamespace(entries=[business_entry]),
        ]

        with patch.object(fetch_news, "FEEDS", feeds), patch.object(
            fetch_news.feedparser, "parse", side_effect=parsed_feeds
        ), redirect_stdout(io.StringIO()):
            stories = fetch_news.fetch_all_feeds()

        self.assertEqual([repeated_link, unique_link], [s["link"] for s in stories])
        self.assertEqual(["India", "Business"], [s["section"] for s in stories])

    def test_fetch_all_feeds_returns_all_entries_and_reports_database_novelty(self):
        entries = [
            {"link": f"https://example.com/story-{index}", "title": f"Story {index}"}
            for index in range(12)
        ]
        existing_id = hashlib.md5(entries[0]["link"].encode()).hexdigest()[:10]
        output = io.StringIO()

        with patch.object(fetch_news, "FEEDS", {"India": "india-url"}), patch.object(
            fetch_news.feedparser,
            "parse",
            return_value=SimpleNamespace(entries=entries),
        ), redirect_stdout(output):
            stories = fetch_news.fetch_all_feeds(existing_story_ids={existing_id})

        self.assertEqual(12, len(stories))
        self.assertIn(
            "India: entries=12, not already in database=11",
            output.getvalue(),
        )

    def test_fetch_all_feeds_skips_failures_and_empty_feeds(self):
        feeds = {
            "Failed": "failed-url",
            "Empty": "empty-url",
            "Malformed": "malformed-url",
            "Good": "good-url",
        }
        good_entry = {"link": "https://example.com/good", "title": "Good story"}
        parsed_feeds = [
            RuntimeError("network error"),
            SimpleNamespace(entries=[]),
            SimpleNamespace(bozo=True, entries=[good_entry]),
            SimpleNamespace(entries=[good_entry]),
        ]
        output = io.StringIO()

        with patch.object(fetch_news, "FEEDS", feeds), patch.object(
            fetch_news.feedparser, "parse", side_effect=parsed_feeds
        ), redirect_stdout(output):
            stories = fetch_news.fetch_all_feeds()

        self.assertEqual(["Good"], [story["section"] for story in stories])
        self.assertEqual(3, output.getvalue().count("Warning:"))
        self.assertIn("Failed: entries=0", output.getvalue())
        self.assertIn("Empty: entries=0", output.getvalue())
        self.assertIn(
            "Malformed: entries=1, not already in database=1 (fetch failed)",
            output.getvalue(),
        )
        self.assertIn("Good: entries=1", output.getvalue())

    def test_refresh_news_keeps_return_shape_and_fetches_all_stories(self):
        existing_ids = {"already-saved"}
        unique_stories = [
            {"id": "story-one", "link": "https://example.com/1"},
            {"id": "story-two", "link": "https://example.com/2"},
        ]
        with patch.object(main, "get_story_ids", return_value=existing_ids), patch.object(
            main, "fetch_all_feeds", return_value=unique_stories
        ) as fetch, patch.object(main, "save_stories", return_value=2), redirect_stdout(
            io.StringIO()
        ):
            result = main.refresh_news()

        self.assertEqual({"fetched": 2, "saved": 2}, result)
        fetch.assert_called_once_with(
            limit=None,
            existing_story_ids=existing_ids,
        )

    def test_stories_route_adds_both_flags(self):
        database_stories = [
            {
                "id": "empty",
                "title": "No summary",
                "summary": "",
                "link": "",
            },
            {
                "id": "politics",
                "title": "Akhilesh discusses SP-Congress alliance",
                "summary": "Leaders discussed their alliance before the next election.",
                "link": "",
            },
            {
                "id": "tariffs",
                "title": "Tariffs may rise",
                "summary": "This report says trade costs could increase in the coming months.",
                "link": "",
            },
        ]
        with patch.object(main, "get_stories", return_value=database_stories):
            stories = main.read_stories()

        by_id = {story["id"]: story for story in stories}
        self.assertFalse(by_id["empty"]["comic_available"])
        self.assertTrue(by_id["politics"]["sensitive"])
        self.assertFalse(by_id["tariffs"]["sensitive"])
        self.assertTrue(by_id["tariffs"]["comic_available"])

    def test_sensitive_includes_serious_political_and_religious_stories(self):
        self.assertTrue(comic.is_sensitive("A truck crash", ""))
        self.assertTrue(comic.is_sensitive("Akhilesh discusses SP-Congress alliance", ""))
        self.assertTrue(comic.is_sensitive("Bulldozer near sacred Sheshnag lake", ""))
        self.assertFalse(comic.is_sensitive("Tariffs may rise", "Trade costs could increase."))

    def test_story_text_migration_is_idempotent(self):
        original_path = database.DATABASE_PATH
        with tempfile.TemporaryDirectory() as temp_dir:
            try:
                database.DATABASE_PATH = Path(temp_dir) / "stories.db"
                database.create_table()
                connection = database.get_connection()
                try:
                    connection.execute(
                        "INSERT INTO stories (id, title, summary) VALUES (?, ?, ?)",
                        ("story-1", "J&amp;K &lt;b&gt;news&lt;/b&gt;", "<p>  A  summary </p>"),
                    )
                    connection.commit()
                finally:
                    connection.close()

                self.assertEqual(database.migrate_story_text(), 1)
                self.assertEqual(database.migrate_story_text(), 0)
                connection = database.get_connection()
                try:
                    story = connection.execute(
                        "SELECT title, summary FROM stories WHERE id = ?",
                        ("story-1",),
                    ).fetchone()
                finally:
                    connection.close()
                self.assertEqual(story["title"], "J&K news")
                self.assertEqual(story["summary"], "A summary")
            finally:
                database.DATABASE_PATH = original_path

    def test_story_comic_cache_is_served_and_force_refresh_regenerates(self):
        story = {
            "id": "story-cache",
            "title": "City opens a new public library",
            "summary": (
                "The library opens on Monday and offers free reading rooms "
                "for local residents."
            ),
            "link": "https://example.com/library",
        }
        panels = [
            SimpleNamespace(dialogue=f"Story panel {index}?", caption=f"STORY PANEL {index}")
            for index in range(1, 5)
        ]
        result = SimpleNamespace(
            image=Image.new("RGB", (32, 32), "#F9D95C"),
            used_image_provider=True,
            panels=panels,
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            cache_root = Path(temp_dir)
            comic_cache = cache_root / "comics"
            metadata_cache = cache_root / "metadata"
            comic_cache.mkdir()
            metadata_cache.mkdir()
            generator_cache = cache_root / "generator_cache"
            with patch.object(main, "V2_COMIC_CACHE_DIR", comic_cache), patch.object(
                main, "V2_COMIC_METADATA_DIR", metadata_cache
            ), patch.object(
                main, "V2_GENERATOR_CACHE_ROOT", generator_cache
            ), patch.object(main, "get_story_by_id", return_value=story), patch.object(
                main.comic_v2_cf,
                "generate_cf_comic",
                return_value=result,
            ) as generate:
                first = main.create_story_comic_v2(
                    "story-cache",
                    style="comic_strip",
                )
                cached = main.create_story_comic_v2(
                    "story-cache",
                    style="comic_strip",
                )
                refreshed = main.create_story_comic_v2(
                    "story-cache",
                    force_refresh=True,
                    style="comic_strip",
                )

            self.assertEqual(first.comic_url, cached.comic_url)
            self.assertEqual(first.comic_url, refreshed.comic_url)
            self.assertTrue(first.comic_url.startswith("/cached-comics/"))
            self.assertTrue(first.used_image_provider)
            self.assertEqual(first.style, "comic_strip")
            self.assertTrue(first.comic_url.endswith("_comic_strip.png"))
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(
                generate.call_args_list[0].kwargs["cache_dir"],
                generator_cache,
            )
            self.assertFalse(generate.call_args_list[0].kwargs["force_refresh"])
            self.assertTrue(generate.call_args_list[1].kwargs["force_refresh"])

    def test_auto_style_uses_editorial_for_short_summaries(self):
        story = {
            "id": "story-short",
            "title": "City opens a new public library",
            "summary": "The library opens on Monday.",
            "link": "",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_root = Path(temp_dir) / "cache"
            comic_cache = cache_root / "comics"
            metadata_cache = cache_root / "metadata"
            comic_cache.mkdir(parents=True)
            metadata_cache.mkdir(parents=True)
            with patch.object(main, "V2_COMIC_CACHE_DIR", comic_cache), patch.object(
                main, "V2_COMIC_METADATA_DIR", metadata_cache
            ), patch.object(
                main, "get_story_by_id", return_value=story
            ), patch.object(
                main.comic_v2_cf,
                "generate_cf_comic",
            ) as generate, patch.object(
                main.comic_v3,
                "generate_comic_script_v3",
                return_value=EDITORIAL_SCRIPT,
            ), patch.object(
                main.comic_v3,
                "select_scene_paths_v3",
                return_value=[],
            ), patch.object(
                main.comic_v3,
                "render_comic_v3",
                side_effect=_save_editorial_test_image,
            ):
                first = main.create_story_comic_v2("story-short")
                cached = main.create_story_comic_v2("story-short")

            self.assertEqual(first.style, "editorial")
            self.assertFalse(first.used_image_provider)
            self.assertEqual(first.comic_url, cached.comic_url)
            self.assertTrue(first.comic_url.endswith("_auto.png"))
            self.assertEqual(cached.style, "editorial")
            generate.assert_not_called()
            self.assertTrue((comic_cache / Path(first.comic_url).name).is_file())

    def test_auto_style_falls_back_to_editorial_when_strip_generation_fails(self):
        story = {
            "id": "story-fallback",
            "title": "City opens a new public library",
            "summary": (
                "The city opened a new public library with free reading rooms "
                "and extended weekend hours for neighborhood residents."
            ),
            "link": "",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_root = Path(temp_dir) / "cache"
            comic_cache = cache_root / "comics"
            metadata_cache = cache_root / "metadata"
            comic_cache.mkdir(parents=True)
            metadata_cache.mkdir(parents=True)
            with patch.object(main, "V2_COMIC_CACHE_DIR", comic_cache), patch.object(
                main, "V2_COMIC_METADATA_DIR", metadata_cache
            ), patch.object(
                main, "get_story_by_id", return_value=story
            ), patch.object(
                main.comic_v2_cf,
                "generate_cf_comic",
                side_effect=RuntimeError("provider unavailable"),
            ) as generate, patch.object(
                main.comic_v3,
                "generate_comic_script_v3",
                return_value=EDITORIAL_SCRIPT,
            ), patch.object(
                main.comic_v3,
                "select_scene_paths_v3",
                return_value=[],
            ), patch.object(
                main.comic_v3,
                "render_comic_v3",
                side_effect=_save_editorial_test_image,
            ):
                response = main.create_story_comic_v2("story-fallback")

            self.assertEqual(response.style, "editorial")
            self.assertFalse(response.used_image_provider)
            self.assertTrue(response.comic_url.endswith("_auto.png"))
            generate.assert_called_once()
            self.assertTrue((comic_cache / Path(response.comic_url).name).is_file())

    def test_explicit_story_styles_use_distinct_cached_image_paths(self):
        story = {
            "id": "story-style-cache",
            "title": "City opens a new public library",
            "summary": (
                "The city opened a new public library with free reading rooms "
                "and extended weekend hours for neighborhood residents."
            ),
            "link": "",
        }
        strip_result = SimpleNamespace(
            image=Image.new("RGB", (32, 32), "#65B9ED"),
            used_image_provider=False,
            panels=[
                SimpleNamespace(dialogue="A strip panel.", caption="A CAPTION")
                for _ in range(4)
            ],
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_root = Path(temp_dir) / "cache"
            comic_cache = cache_root / "comics"
            metadata_cache = cache_root / "metadata"
            comic_cache.mkdir(parents=True)
            metadata_cache.mkdir(parents=True)
            with patch.object(main, "V2_COMIC_CACHE_DIR", comic_cache), patch.object(
                main, "V2_COMIC_METADATA_DIR", metadata_cache
            ), patch.object(
                main, "get_story_by_id", return_value=story
            ), patch.object(
                main.comic_v2_cf,
                "generate_cf_comic",
                return_value=strip_result,
            ), patch.object(
                main.comic_v3,
                "generate_comic_script_v3",
                return_value=EDITORIAL_SCRIPT,
            ), patch.object(
                main.comic_v3,
                "select_scene_paths_v3",
                return_value=[],
            ), patch.object(
                main.comic_v3,
                "render_comic_v3",
                side_effect=_save_editorial_test_image,
            ):
                strip = main.create_story_comic_v2(
                    "story-style-cache",
                    style="comic_strip",
                )
                editorial = main.create_story_comic_v2(
                    "story-style-cache",
                    style="editorial",
                )

        self.assertNotEqual(strip.comic_url, editorial.comic_url)
        self.assertTrue(strip.comic_url.endswith("_comic_strip.png"))
        self.assertTrue(editorial.comic_url.endswith("_editorial.png"))
        self.assertEqual(strip.style, "comic_strip")
        self.assertEqual(editorial.style, "editorial")

if __name__ == "__main__":
    unittest.main()