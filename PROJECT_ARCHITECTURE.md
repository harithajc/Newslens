# NewsLens / PanelPulse Architecture and Pipeline

This document records the architecture observed in the checked-in source, not only the plans in the project documentation. The repository was reviewed read-only; the technical details below describe the current implementation.

## 1. System Architecture and Core Components

### Repository structure

- Root:
  - `README.md` describes the product, intended ML ranking and the planned work.
  - `stories.csv` is a data file.
  - `export_unlabeled.py` exports unlabelled stories from the SQLite database for annotation.
  - `docs/API_CONTRACT.md` documents the current API contract.
  - `.github/copilot-instructions.md`, `.vscode/settings.json`, and `.gitignore` provide repository/editor configuration.
  - Environment files are used for credentials. Their values are intentionally not included here.
- `APP/backend/`:
  - `main.py` creates the FastAPI application, CORS rules, static mounts, scheduled refresh, and original and v2 comic routes.
  - `fetch_news.py` reads and cleans Times of India RSS feeds.
  - `database.py` stores and reads stories in SQLite, normalizes publication dates, and runs migrations.
  - `story_text.py` cleans story text and decides whether a summary qualifies for a comic.
  - `newslens.db` is the SQLite database.
  - `newslens_demo.html` is a separate, older demo interface.
  - `requirements.txt` lists backend and comic-generator dependencies.
  - `test_database.py` and `test_story_features.py` contain backend tests.
  - `__init__.py` identifies the package.
- `APP/frontend/`:
  - `index.html` defines the current page structure.
  - `app.js` calls the API and handles stories, filters, settings, and comic generation.
  - `styles.css` styles the responsive interface.
  - This is plain HTML, CSS, and JavaScript; React and Tailwind are described as plans, not used here.
- `APP/ml/`:
  - `count_labels.py` counts completed annotation labels.
  - `export_for_labeling.py` exports stories for annotation.
  - `labeled_ai_batch1.csv` through `labeled_ai_batch6.csv`, `labeling_batch_1.csv`, and `labeling_sheet.csv` contain labeling data.
  - There is no checked-in model training or inference implementation.
- `PanelPulse_ComicGenerator/`:
  - `Generator/comic_generator.py` implements the original fact-bounded Pillow comic generator.
  - `Generator/README.md`, `Generator/__init__.py`, `README.md`, and `requirements.txt` document/package it.
  - `Images/sample-image.png` is a sample comic; `output/` contains three generated PNG files.
- `PanelPulse_v2/`:
  - `cf_comic_generator.py` implements the current Cloudflare Workers AI / Pillow comic-strip generator.
  - `cf_comic_generator.py.bak` is a backup copy of an earlier implementation.
  - `comic.py` implements deterministic topic, scene, and sensitivity logic and a local Pillow renderer.
  - `comic_v3.py` implements a separate editorial storyboard renderer.
  - `sensitive_words.py` contains tragic, political, religious, and leader-name terms used by sensitivity checks.
  - `learning_steps/step1_blank.py` through `step7_scenes.py` are progressive Pillow examples.
  - `test_cf_comic.py`, `test_comic_v3.py`, and `test_sensitive.py` contain generator tests.
  - `output/` is empty in the inspected checkout.
- `PanelPulse_v2/scene_art/`:
  - Contains 18 top-level topic/robot JPEGs, including topic art such as `health.jpeg`, `money.jpeg`, and `weather.jpeg`, plus robot poses.
  - `Kenny_bg/` contains 158 PNG background assets.
  - `Kenny_ui/` contains 868 PNGs, 434 SVGs, and two fonts.
  - `Academic Growth And Learning Tools Icons Collection/` contains 21 SVG icons.
  - `New folder/` is empty.
  - In total, the directory contains about 1,501 files. The active generators primarily select named top-level art; the larger packs are also present.
- `PanelPulse_v2/cache/` and `PanelPulse_v2/generated_cache/`:
  - At inspection time, `cache/` contained 25 hash-named story directories and 17 mascot cutouts: 124 files total, about 115.8 MB. Story directories store four panel images and, for some stories, `story_copy.json`.
  - `generated_cache/comics/` contained 15 rendered comic PNGs, and `generated_cache/comic_metadata/` contained 15 JSON metadata files.
  - Cache contents are generated runtime data, not source modules.

### Technologies and actual behavior

- FastAPI serves the API; Uvicorn is the documented ASGI server.
- `feedparser` reads TOI RSS feeds; APScheduler runs a 30-minute refresh job.
- SQLite stores story records. The current schema includes `id`, `title`, `summary`, `link`, `source`, `published`, `fetched_at`, and `section`.
- Pillow handles image processing, local fallback art, text, speech bubbles, and final composition.
- The v2 comic-strip path optionally calls Cloudflare Workers AI:
  - `@cf/meta/llama-3.1-8b-instruct-fp8-fast` for comic copy.
  - `@cf/black-forest-labs/flux-1-schnell` for panel backgrounds.
- The original `PanelPulse_ComicGenerator` optionally calls Hugging Face inference with the `black-forest-labs/FLUX.1-schnell` model; it has a local Pillow fallback.
- The backend requirements include scikit-learn, pandas, and joblib, but no current application code trains or calls an ML ranking model. `get_stories()` orders by `fetched_at DESC`; there is no active `importance_score` calculation. The checked-in ML directory contains annotation tools and data, not a ranker.
- `python-dotenv` is imported by the application and generators, but is not declared in the checked-in requirements files.

## 2. End-to-End Data and Comic Generation Pipeline

### News ingestion and storage

1. `fetch_news.py` defines six Times of India RSS feeds: Top, Most recent, India, World, Business, and Sports.
2. `feedparser` parses each feed. Each entry is converted to a story with a link-derived ID, title, summary, URL, source, publication date, and feed section.
3. Text is HTML-unescaped, stripped of markup, and whitespace-normalized. The source is set to “Times of India.”
4. `fetch_all_feeds()` skips empty or malformed feeds, catches individual feed errors, and removes duplicate links across feeds. Existing story IDs are counted for reporting but are not filtered out at this stage.
5. `refresh_news()` calls `save_stories()`. SQLite inserts use `INSERT OR IGNORE`, so already-stored IDs are not duplicated. Publication dates are normalized to ISO timestamps in India Standard Time.
6. On startup, the backend runs date and story-text migrations and schedules a refresh every 30 minutes. Manual refresh is also available. The startup hook schedules the job; it does not immediately fetch stories.
7. `get_stories()` filters by section when requested and sorts by `fetched_at DESC`.

**Ranking is not implemented in the current request path.** Despite README and product descriptions of importance ranking, the live API currently returns newest-fetched stories rather than model-ranked stories.

### Comic selection and copy

The v2 story route supports `auto`, `comic_strip`, and `editorial` styles. In `auto`, a cleaned summary qualifies for comic-strip generation when it has at least 40 characters and is not equivalent to the headline after normalization. Otherwise, the route uses the editorial renderer. Explicit styles select their corresponding renderer directly.

#### Cloudflare comic-strip path

1. The generator cleans the headline and summary and creates a deterministic four-panel script as a fallback. The fallback uses headline/summary sentences, topic keywords, scene prompts, banner logic, and predefined captions/questions.
2. When Cloudflare credentials are available, the generator calls Llama 3.1 with instructions for four short dialogues, four scene descriptions, panel-specific robot poses, two footer captions, and a banner title. It parses and normalizes the response. If credentials are absent or a request, parse, or validation fails, it uses deterministic copy.
3. The copy and panel data are associated with a SHA-256 story key. The generator can reuse cached story copy unless `force_refresh` is set.

### Mascot pose selection and preparation

1. The generator discovers mascot-like image files under `scene_art/`, favoring standalone `mascot_*.png` sprites when available.
2. Topic keywords and a deterministic four-panel narrative arc choose poses. Domain-specific poses are only accepted when the headline or summary supports that topic. Valid LLM pose hints can take priority when they pass the same safety checks.
3. For older topic artwork, the generator crops the mascot region and removes corner-connected background pixels. Standalone sprites use a separate background-removal path. The magnifier lens is filled explicitly.
4. Cleaned cutouts are cached by source-art identity. Pillow dilates the alpha silhouette and composites it with white to create a die-cut sticker border.

### Panel background generation and composition

1. Each of the four panel prompts is sent to Cloudflare’s `flux-1-schnell` endpoint with `steps: 4`. Prompts specify scenery, panel-specific framing, and exclusions such as characters, robots, text, and speech bubbles.
2. A `ThreadPoolExecutor(max_workers=4)` runs the panel background jobs concurrently. Existing panel backgrounds are reused unless `force_refresh` is true.
3. Missing credentials, provider errors, and invalid image responses return no generated background for that panel; the generator draws a local fallback background instead.
4. Pillow fits each background to the panel, places a mascot on alternating sides, draws the speech bubble on the opposite side, and adds optional captions. The resulting two-by-two comic includes an AI-assisted/source header and a banner pill between the panel rows. Text is rendered in code, not embedded in generated artwork.

### Cache layers

- The API’s saved-story cache uses SHA-256 of `story_id:style` to name the rendered PNG and its JSON metadata.
- The CF generator’s internal story key is SHA-256 of a version prefix plus `story_id`; it stores per-panel background images and optional `story_copy.json` beneath that key.
- Mascot cutouts are cached separately using a hash of their source-art identity.
- Manual v2 comics derive a SHA-256-based ID from headline, summary, and source URL. Their returned rendered file uses a UUID filename.
- Consequently, caching is layered: final API output/metadata, internal copy/backgrounds, and processed mascot cutouts each have distinct paths and keys.

## 3. Web Application Request-to-Screen Lifecycle

### Initial load and filtering

1. `index.html` loads the frontend JavaScript and styles.
2. `app.js` reads the optional server URL from local storage, displays the current date, wires event handlers, checks `/health`, and requests `/api/stories?limit=30`.
3. Section filter clicks issue a new `/api/stories` request with a `section` parameter. Search text filters the already-loaded stories in the browser.
4. Story cards link to the original TOI article. The comic button is shown only when `comic_available` is true and `sensitive` is false.

### Opening a story comic

1. Clicking a comic button opens the comic dialog and sends a POST to `/api/v2/stories/{story_id}/comic` with the selected style. `force_refresh` is omitted, so it defaults to false.
2. The backend checks the story/style image and metadata cache. If valid cached content exists, it returns it; otherwise it renders the selected comic and saves the result.
3. The browser displays the image and the returned panel titles/captions. The image URL receives a timestamp query parameter to avoid stale browser image caching.

### Regeneration and failures

1. Clicking **Regenerate** sends the same POST with `force_refresh=true`.
2. This bypasses the saved-story cache, and the flag is passed to the CF generator so it bypasses cached story copy, backgrounds, and mascot cutouts.
3. Provider errors can fall back to deterministic story copy and/or local panel backgrounds. In `auto`, a failed comic-strip render falls back to the editorial renderer. Explicit strip failures return HTTP 500.
4. The frontend displays an error state for non-success responses. It has no dedicated rate-limit message or retry policy; rate-limit/provider failures are handled through the backend fallback paths where possible.

### FastAPI endpoints

| Method and path | Inputs | Response |
|---|---|---|
| `GET /` | None | Serves `APP/frontend/index.html`. |
| `GET /demo` | None | Serves `APP/backend/newslens_demo.html`. |
| `GET /health` | None | `{"status":"ok"}`. |
| `GET /api/stories` | `limit` (default 50), optional `section` | List of story fields plus `comic_available` and `sensitive`. |
| `POST /api/refresh` | No body | `{"fetched": n, "saved": n}`. |
| `POST /api/comics` | JSON `ComicRequest`: required headline; optional summary, source URL, and style | HTTP 201; original generator result with comic URL, image-provider flag, and four panel records. |
| `POST /api/stories/{story_id}/comic` | Story ID in path; no body | HTTP 201 from the original generator; 404 if the story is missing. |
| `POST /api/v2/comics` | JSON `ComicRequest`; style is `auto`, `comic_strip`, or `editorial` | HTTP 201; v2 comic URL, provider flag, panels, sensitivity flag, and rendered style. |
| `POST /api/v2/stories/{story_id}/comic` | Story ID in path; optional `force_refresh` (false) and `style` (`auto`) query parameters | HTTP 201 with cached/generated v2 comic; 404 if the story is missing. |

Static files are mounted at `/frontend`, `/comics`, and `/cached-comics`.

## 4. Quick Review and Viva Summary

- Four concurrent panel jobs reduce waiting time for image-provider calls.
- SHA-256-based cache keys avoid regenerating cached story assets and saved comics.
- Keyword matching, safety constraints, narrative arcs, and optional pose hints provide context-aware mascot staging.
- Prompts constrain scenery and forbid model-generated text; Pillow adds accurate lettering and layout afterward.
- Deterministic copy, local backgrounds, and editorial fallback keep parts of the pipeline usable when providers fail.
- The active NewsLens feed path does not yet score or rank stories by importance.

## Implementation and documentation caveats

- `docs/API_CONTRACT.md` and a backend test expect `/` to serve the demo page; current `main.py` serves the newer frontend at `/` and the demo at `/demo`.
- The ML dependencies and labeling CSVs do not correspond to a checked-in ranker.
- `python-dotenv` is imported but is absent from the checked-in requirements.
- Some checked-in tests appear out of sync with the current generator implementation; tests were not run as part of this read-only review.
