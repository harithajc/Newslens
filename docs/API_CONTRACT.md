# NewsLens API contract

## Stories

`GET /api/stories` returns story objects with the existing story fields plus:

- `comic_available` (boolean): true only when the cleaned summary contains at least 40 characters and is not the title after ignoring case, spaces, and punctuation.
- `sensitive` (boolean): true for serious, political, or religious stories.

The frontend must hide **See as comic** when `comic_available` is false or `sensitive` is true.

## Comics

Existing comic routes and response fields remain available. The v2 comic responses include the additional `sensitive` boolean.

### PanelPulse v2

`GET /` serves the NewsLens demo page. Both v2 comic routes return `201 Created`.

#### `POST /api/v2/comics`

Create a comic from a supplied story. The JSON request body accepts:

```json
{
  "headline": "A story headline",
  "summary": "A short story summary",
  "source_url": "https://example.com/story",
  "style": "auto"
}
```

`headline` is required (1–300 characters). `summary` and `source_url` are optional and default to an empty string; their maximum lengths are 2,000 and 2,048 characters respectively. `style` is optional and defaults to `auto`; supported values are `auto`, `comic_strip`, and `editorial`.

#### `POST /api/v2/stories/{story_id}/comic`

Create a comic from a saved story. The story id is supplied in the URL; this route has no request body. It accepts `style` as an optional query parameter with the same values and default as the manual route. `force_refresh` remains available to bypass the cached image.

`comic_strip` always uses the PanelPulse CF comic generator. `editorial` always uses the PanelPulse v3 storyboard renderer. `auto` selects the comic strip when the summary is clean and at least 40 characters; otherwise it uses the editorial renderer. If comic-strip generation fails in auto mode, it falls back to editorial.

Both routes return a JSON object with:

- `comic_url` (string): URL path to the generated comic image.
- `used_image_provider` (boolean): whether an external image provider was used.
- `panels` (array): panels, each with `title`, `caption`, and `dialogue` strings.
- `sensitive` (boolean): whether the story is sensitive.
- `style` (string): the layout actually rendered, either `comic_strip` or `editorial` (including when auto falls back).

The story route returns `404 Not Found` with `{"detail":"Story not found"}` when `story_id` does not identify a saved story.