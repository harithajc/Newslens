import hashlib
import feedparser

if __package__:
    from .story_text import clean_story_text
else:
    from story_text import clean_story_text

FEEDS = {
    "Top": "https://timesofindia.indiatimes.com/rssfeedstopstories.cms",
    "Most recent": "https://timesofindia.indiatimes.com/rssfeedmostrecent.cms",
    "India": "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms",
    "World": "https://timesofindia.indiatimes.com/rssfeeds/296589292.cms",
    "Business": "https://timesofindia.indiatimes.com/rssfeeds/1898055.cms",
    "Sports": "https://timesofindia.indiatimes.com/rssfeeds/4719148.cms",
}


def _story_from_entry(entry, feed_name):
    link = entry.get("link", "")
    return {
        "id": hashlib.md5(link.encode()).hexdigest()[:10],
        "title": clean_story_text(entry.get("title", "")),
        "summary": clean_story_text(entry.get("summary", "")),
        "link": link,
        "source": "Times of India",
        "published": entry.get("published", ""),
        "section": feed_name,
    }


def fetch_headlines(limit=10, feed_name="Top"):
    feed = feedparser.parse(FEEDS[feed_name])
    return [
        _story_from_entry(entry, feed_name)
        for entry in feed.entries[:limit]
    ]


def fetch_all_feeds(limit=None, existing_story_ids=None):
    """Fetch every configured feed and skip feeds that fail."""
    combined = []
    seen_links = set()
    existing_story_ids = existing_story_ids or set()
    for feed_name in FEEDS:
        entry_count = 0
        new_count = 0
        try:
            feed = feedparser.parse(FEEDS[feed_name])
            entries = getattr(feed, "entries", [])
            entry_count = len(entries)
            selected_entries = entries if limit is None else entries[:limit]
            feed_stories = [
                _story_from_entry(entry, feed_name)
                for entry in selected_entries
            ]
            new_count = sum(
                story["id"] not in existing_story_ids for story in feed_stories
            )
            if getattr(feed, "bozo", False):
                print(
                    f"Warning: {feed_name}: entries={entry_count}, "
                    f"not already in database={new_count} "
                    "(fetch failed); skipping.",
                    flush=True,
                )
                continue
            if not entries:
                print(
                    f"Warning: {feed_name}: entries=0, "
                    "not already in database=0 (no entries); skipping.",
                    flush=True,
                )
                continue

            unique_feed_stories = []
            feed_links = set()
            for story in feed_stories:
                link = story["link"]
                if link:
                    if link in seen_links or link in feed_links:
                        continue
                    feed_links.add(link)
                unique_feed_stories.append(story)

            combined.extend(unique_feed_stories)
            seen_links.update(feed_links)
            print(
                f"{feed_name}: entries={entry_count}, "
                f"not already in database={new_count}",
                flush=True,
            )
        except Exception as exc:
            print(
                f"Warning: {feed_name}: entries={entry_count}, "
                f"not already in database={new_count} "
                f"({type(exc).__name__}); skipping.",
                flush=True,
            )
    return combined