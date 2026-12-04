# `scraper.py` — Ψ-4ndr0666 Omni-Enumerator & Site-Index Crawler (`v6.0.0-CERTIFIED`)

High-performance, asynchronous Python 3 CLI and interactive console for:

1. **Gallery / Site-Index Crawling (`--index`):** Enumerating alphanumeric, Base62, Base64url, Base36, Base58, hex, custom-alphabet, explicit-list, or bracket-pattern gallery identifiers (e.g., `https://pixhost.to/gallery/LpsJ7` -> `LpsJ8`, `LpsJ9`, `LpsK1`, `LpsK2`) and Goonbox albums (`https://goonbox.cr/a/d3DNEwfG68R`) via API + DOM fallback, with a persistent **TreeWalker (`--walk`)**, **auto-expanding cursor (`--auto-expand`)**, **discovery harvesting (`--discover-from`)**, **optional ATSCAN dork/brute delegation (`--atscan-dork`, `--atscan-brute`)**, **optional Scrapy multi-hop spidering (`--scrapy-crawl`)**, 48-bit CSPRNG high-entropy guard, **multi-proxy rotation (`--proxy` / `--proxy-list`)**, **per-request User-Agent rotation (`--random-agent`)**, and **custom soft-404 string filtering (`--no-string`)**.

2. **Standalone Wordlist Generation (`--emit-wordlist`):** Generating deterministic sequences, bracketed patterns, explicit ID lists, and CSPRNG random slug pools to disk atomically without making network requests—ready to feed into `scraper.py --ids-file`, `--atscan-brute`, or `ffuf`.

3. **Sequential Numeric Brute-Force (`--brute`):** Zero-padded numeric asset enumeration with intelligent multi-token URL formatting (isolating sequence counters while ignoring hex hashes and resolution suffixes) and automatic unpadded fallback on `404`/`403`.

4. **Recursive DOM Extraction (`--scrape`):** Single-page HTML/DOM scraping with direct-asset detection, parent-gallery fallback, Pixhost thumbnail-to-full-image normalization, Goonbox `/img/<id>` API resolution, and target-type filtering.

## Table of Contents

* [Requirements & Installation](#requirements--installation)
* [Quick Start & Popular Usage Recipes](#quick-start--popular-usage-recipes)
* [Persistent TreeWalker (`--walk`) & Auto-Expanding Frontier (`--auto-expand`)](#persistent-treewalker---walk---auto-expanding-frontier---auto-expand)
* [Goonbox.cr Support (`/a/<slug>` & `/img/<id>`)](#goonboxcr-support-aslug--imgid)
* [External Integrations (ATSCAN, Scrapy, `gallery-dl`, `aria2c`)](#external-integrations-atscan-scrapy-gallery-dl-aria2c)
* [Operational Modes & Auto-Detection](#operational-modes--auto-detection)
* [Complete CLI Reference](#complete-cli-reference)
* [Identifier Alphabets & Pattern Syntax](#identifier-alphabets--pattern-syntax)
* [Target-Type Filtering (`--target-type`)](#target-type-filtering---target-type)
* [Idempotent Saving, Resume & Output Schemas](#idempotent-saving-resume--output-schemas)
* [HTTP Transport, Proxy Rotation, Retries & WAF Handling](#http-transport-proxy-rotation-retries--waf-handling)
* [Interactive Console Menu (`--menu`)](#interactive-console-menu---menu)
* [Environment & XDG Directories](#environment--xdg-directories)
* [Testing & Benchmarking](#testing--benchmarking)

## Requirements & Installation

* **Python:** 3.10+ (zero mandatory third-party packages — runs cleanly on the Python standard library alone, including proxy support via `_StdlibAsyncClient`).
* **Optional accelerators & integrations:**
  * `httpx[http2,socks]` — enables async HTTP/2 connection pooling and HTTP/HTTPS/SOCKS5 proxy pools (automatically falls back to the built-in `CookieJar`- and `ProxyHandler`-backed `_StdlibAsyncClient` when absent).
  * `beautifulsoup4` + `lxml` — enables DOM/HTML parsing (automatically falls back to `html.parser` or pre-compiled regex extractors when absent).
  * `scrapy` — optional Python package / CLI (`scrapy runspider`) used when `--scrapy-crawl` is enabled.
  * `gallery-dl` and/or `aria2c` — optional external binaries in `PATH` used when `--download` is requested (`--downloader auto` prefers `gallery-dl` and falls back to `aria2c`).
  * `atscan` (in `PATH`) or `perl ./ATSCAN/atscan.pl` — optional external scanner used when `--atscan-dork` or `--atscan-brute` is requested.

```bash
# Install optional Python dependencies from requirements.txt
pip install -r requirements.txt
```

## Quick Start & Popular Usage Recipes

### 1. Automated Expanding Frontier (`--auto-expand` + `--walk`) — Recommended

Re-run the **exact same command** to automatically probe the next 25 unseen IDs outward from `LpsJ7` (`+/-` alternating cursor persisted in `site-index.json`) while walking any linked galleries — no manual `--radius` or `--steps` bumping needed:

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --walk --auto-expand --batch-size 25 --max-waves 1 \
  --target-type albums --concurrency 4 --delay 0.25 \
  --index-out site-index.json --map-out site-map.md \
  --store albums.txt --resume
```

Run continuously across multiple waves (e.g., 10 waves of 25 IDs = 250 IDs, stopping early if 50 consecutive IDs are 404/empty):

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --walk --auto-expand --batch-size 25 --max-waves 10 --max-empty-streak 50 \
  --target-type albums --concurrency 4 --delay 0.25 \
  --index-out site-index.json --map-out site-map.md \
  --store albums.txt --resume
```

### 2. Goonbox.cr Album Extraction & High-Entropy Discovery (`https://goonbox.cr/a/<slug>`)

Uses Goonbox's paginated JSON API (`/api/albums/<slug>/images?page=<N>`) with automatic HTML DOM fallback, 48-bit high-entropy slug protection, ATSCAN dork harvesting, proxy rotation, and User-Agent rotation:

```bash
# Extract all full-resolution image URLs from a known Goonbox album
python3 scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" \
  --target-type images --random-agent --concurrency 4 --delay 0.25 \
  --index-out goonbox-index.json --map-out goonbox-map.md \
  --store goonbox-images.txt --resume

# Auto-derive ATSCAN dork (site:goonbox.cr/a/) + extract outbound links + walk
python3 scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" \
  --atscan-dork auto --atscan-getlinks --walk \
  --target-type albums --random-agent --concurrency 4 --delay 0.25 \
  --index-out goonbox-index.json --map-out goonbox-map.md \
  --store goonbox-albums.txt --resume

# Harvest unlisted /a/<slug> links from dork dumps, bookmarks, or hub pages via proxies
python3 scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" \
  --discover-from dork_results.html --discover-from bookmarks.txt \
  --walk --random-agent --proxy-list proxies.txt \
  --no-string "album not found" --concurrency 6 --delay 0.35 \
  --index-out goonbox-index.json --map-out goonbox-map.md --resume

# If Cloudflare/WAF challenges automated requests, pass your browser cookies:
python3 scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" \
  -H "Cookie: cf_clearance=YOUR_COOKIE_HERE" \
  --target-type images --store goonbox-images.txt --resume
```

### 3. Standalone Candidate Wordlist Emission (`--emit-wordlist`)

Generate candidate slugs to a file without issuing HTTP probes (for feeding into `--ids-file`, `--atscan-brute`, or `ffuf`):

```bash
# Emit 5,000 unique 11-character CSPRNG Base62 slugs
python3 scraper.py -u "https://goonbox.cr/a/d3DNEwfG68R" \
  --sample-random 5000 --alphabet base62 \
  --emit-wordlist slugs.txt

# Emit a deterministic bracket-pattern wordlist
python3 scraper.py -u "https://pixhost.to/gallery/LpsJ7" \
  --pattern "Lps[J-K][0-9]" \
  --emit-wordlist pixhost_slugs.txt
```

### 4. Polite Forward-Step Gallery Crawl (`--steps`, `--concurrency`, `--delay`)

Probe 50 Base62 IDs forward from `LpsJ7` at 4 concurrent requests with a `0.3s` polite delay:

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --steps 50 --alphabet base62 \
  --concurrency 4 --delay 0.3 \
  --index-out site-index.json --map-out site-map.md \
  --store discovered.txt --resume
```

### 5. Inclusive Range Crawl (`--end-id`)

Crawl every identifier from `LpsJ7` through `LpsK2` inclusive under Base62:

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --end-id LpsK2 --alphabet base62 \
  --concurrency 6 --delay 0.25 \
  --index-out site-index.json --map-out site-map.md --resume
```

### 6. Symmetric Neighborhood Crawl Around a Known ID (`--radius`)

Probe 20 IDs before and 20 IDs after `LpsJ7` (41 IDs total):

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --radius 20 --alphabet base62 \
  --concurrency 5 --delay 0.2 \
  --index-out site-index.json --map-out site-map.md --resume
```

### 7. Bracket-Pattern Crawl (`--pattern`) + Graph Discovery (`--walk` / `--follow-galleries`)

Expand `Lps[J-K][0-9]` (`LpsJ0`..`LpsJ9`, `LpsK0`..`LpsK9`) and automatically BFS-walk any same-host `/gallery/<id>` or `/a/<slug>` links found inside valid pages:

```bash
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --pattern "Lps[J-K][0-9]" --walk --max-depth 3 \
  --concurrency 6 --delay 0.25 --max-pages 5 \
  --index-out site-index.json --map-out site-map.md --resume
```

### 8. Save ONLY Album/Gallery URLs vs. ONLY Individual Image URLs (`--target-type`)

```bash
# Albums / galleries only (writes only valid gallery URLs to albums.txt; omits image sub-bullets in site-map.md)
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --auto-expand --batch-size 25 --target-type albums \
  --concurrency 4 --delay 0.25 \
  --index-out site-index.json --map-out site-map.md --store albums.txt --resume

# Individual images only (normalizes Pixhost thumbnails to full imgN.pixhost.to/images/... URLs)
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --steps 25 --target-type images \
  --concurrency 4 --delay 0.25 \
  --store images.txt
```

### 9. Explicit IDs via CLI or File (`--ids` / `--ids-file`)

```bash
# Inline comma-separated IDs
python3 scraper.py --index -u "https://pixhost.to/gallery/{}" \
  --ids "LpsJ7,LpsJ8,LpsJ9,LpsK1,LpsK2" \
  --concurrency 4 --delay 0.2 --index-out site-index.json --map-out site-map.md

# Newline-delimited IDs file (# comments and blank lines are ignored)
python3 scraper.py --index -u "https://pixhost.to/gallery/{}" \
  --ids-file gallery_ids.txt \
  --concurrency 4 --delay 0.2 --index-out site-index.json --resume
```

### 10. Zero-Padded Numeric Sequence Brute-Force (`--brute`)

```bash
# Explicit template
python3 scraper.py --brute -u "https://target.com/img_{}.jpg" \
  --min 1 --max 50 --pad 3 --store valid.txt

# Single concrete Pixieset/CDN URL (automatically isolates `021` with pad=3, ignoring hex hash `d369bc98` and width `2500`)
python3 scraper.py -u "https://images-pw.pixieset.com/site/B8vK3b/PVny4z/SOF_3381-021-d369bc98-2500.jpg" \
  --min 1 --max 100 --store pixieset.txt
```

### 11. Recursive DOM Scrape (`--scrape`) & Scrapy Pre-Crawl (`--scrapy-crawl`)

```bash
python3 scraper.py --scrape -u "https://target.com/hub" \
  --target-type albums \
  --random-agent --proxy http://127.0.0.1:8080 \
  -H "Authorization: Bearer token123" \
  -H "Referer: https://target.com/" \
  --store hub_albums.txt

# Ephemeral Scrapy spider pre-crawl feeding into SiteIndex
python3 scraper.py --index -u "https://target.com/hub" \
  --scrapy-crawl --scrapy-depth 2 --walk \
  --index-out site-index.json --map-out site-map.md
```

### 12. Bulk Download via `gallery-dl` or `aria2c` (`--download`, `--downloader`)

```bash
# Auto-select downloader (gallery-dl if installed, otherwise aria2c)
python3 scraper.py --index -u "https://pixhost.to/gallery/LpsJ7" \
  --steps 10 --target-type images --concurrency 4 --delay 0.3 \
  --store images.txt --download

# Force high-concurrency aria2c for resolved direct image URLs
python3 scraper.py --index -u "https://goonbox.cr/a/d3DNEwfG68R" \
  --target-type images --download --downloader aria2c
```

### 13. Interactive Console Menu (`--menu`)

```bash
python3 scraper.py --menu
# Or pre-seed a URL into the interactive menu:
python3 scraper.py --menu -u "https://pixhost.to/gallery/LpsJ7"
```

## Persistent TreeWalker (`--walk`) & Auto-Expanding Frontier (`--auto-expand`)

In earlier versions, continuing an alphanumeric crawl required manually incrementing `--radius` or `--steps` on each run. `scraper.py` persists a BFS TreeWalker and an auto-expanding cursor directly inside `--index-out` (`site-index.json`):

* **`--walk` (BFS TreeWalker):** Persists `frontier_queue` (`[{"id": "...", "url": "...", "depth": N}, ...]`) inside `site-index.json`. Any linked same-host galleries (`/gallery/<id>`, `/a/<slug>`, `/album/<id>`) discovered during a crawl are queued up to `--max-depth` (default `3`), and interrupted runs resume right where the queue left off without re-fetching probed IDs.
* **`--auto-expand`:** Persists a `cursor` (`{"seed_id": "...", "seed_num": N, "lo": L, "hi": H, "alphabet": "base62", "width": W, "waves_completed": K}`) inside `site-index.json`. Each wave automatically generates the next `--batch-size` (default `25`) unseen IDs expanding symmetrically outward (`+1, -1, +2, -2, ...`) from the seed ID, skipping anything already in `probed_ids`.
* **High-Entropy CSPRNG Guard (`>= 48` bits):** When a seed slug has `>= 48` bits of keyspace entropy (e.g., an 11-character Base62 Goonbox slug at `~65.5` bits), `--auto-expand`, `--steps`, and `--radius` are automatically paused to avoid `100%` 404 sweeps unless `--force-sequential` is explicitly passed. Use `--discover-from`, `--atscan-dork`, and `--walk` for high-entropy keyspaces.
* **`--max-waves N`:** Controls how many auto-expand waves execute per invocation (default `1`; set `0` for continuous waves up to `--max-ids` or Ctrl-C).
* **`--max-empty-streak N`:** Circuit breaker that stops auto-expansion early after `N` consecutive non-valid (`404` / `soft_404` / `empty`) probes (`0` disables the circuit breaker).

## Goonbox.cr Support (`/a/<slug>` & `/img/<id>`)

* **Album URLs (`https://goonbox.cr/a/<slug>`):** Auto-detected as `--index` mode. `scraper.py` queries the paginated JSON API `GET https://goonbox.cr/api/albums/<slug>/images?page=<N>` (respecting `pagination.last_page` and `--max-pages`), extracts `original_url` and `thumb_url`, and automatically falls back to HTML DOM extraction if the endpoint returns non-JSON or `403`.
* **Single Image Pages (`https://goonbox.cr/img/<id>`):** In `--scrape` mode, resolves the original image URL via `GET https://goonbox.cr/api/images/<id>` before falling back to DOM parsing.
* **Linked Albums & TreeWalker:** When `--walk` or `--follow-galleries` is enabled on a Goonbox page, same-host `/a/<slug>` links are automatically extracted and queued.

## External Integrations (ATSCAN, Scrapy, `gallery-dl`, `aria2c`)

All external subsystems are optional and degrade gracefully when absent:

* **ATSCAN (`--atscan-dork`, `--atscan-brute`):** Resolves `atscan` from `PATH`, or falls back to `perl ./ATSCAN/atscan.pl`. Passing `--atscan-dork auto` derives `site:<host>/a/` or `site:<host>/gallery/` from `-u`. Add `--atscan-getlinks` to pass `--getlinks` so ATSCAN extracts outbound links from dorked pages.
* **Scrapy (`--scrapy-crawl`):** Generates a self-contained ephemeral spider (`scrapy runspider`) with `AutoThrottle`, proxy/UA forwarding, and JSONL output, feeding discovered URLs back into `discover_sources` / `SiteIndex`.
* **Downloaders (`--download`, `--downloader`):** Supports `gallery-dl` and `aria2c` (`-x 8 -s 8 -j 8`). `--downloader auto` uses `gallery-dl` when available and falls back to `aria2c`.

## Operational Modes & Auto-Detection

When none of `--index`, `--brute`, or `--scrape` is explicitly passed, `scraper.py` selects the mode automatically:

1. **`--index`** is selected if any index flag is supplied (`--steps`, `--radius`, `--end-id`, `--ids`, `--ids-file`, `--pattern`, `--discover-from`, `--atscan-dork`, `--atscan-brute`, `--sample-random`, `--walk`, `--auto-expand`, `--index-out`, `--map-out`) **or** if the URL path matches a gallery/album URL (`/gallery/<id>` or Goonbox `/a/<slug>`).
2. **`--brute`** is selected if the URL contains `{}` **or** points to a direct image asset containing a numeric sequence token.
3. **`--scrape`** is selected for all other web pages.

## Complete CLI Reference

### Core & Mode Selection

| Flag | Default | Description |
| :--- | :--- | :--- |
| `positional_url` | `None` | Optional positional target URL (equivalent to `-u` / `--url`). |
| `-u URL`, `--url URL` | `None` | Target URL (supports `{}` template, gallery/album seed URL, or concrete asset URL). |
| `-m`, `--menu` | `False` | Launch the interactive console menu (CLI flags override menu defaults where specified). |
| `--index` | `False` | Enable alphanumeric / Base62 / pattern / Goonbox gallery crawler & site-index builder (mutually exclusive with `--brute`, `--scrape`). |
| `--brute` | `False` | Enable sequential zero-padded numeric brute-force (mutually exclusive with `--index`, `--scrape`). |
| `--scrape` | `False` | Enable recursive single-page DOM extraction (mutually exclusive with `--index`, `--brute`). |
| `--emit-wordlist FILE` | `None` | Write generated candidate IDs (from `--pattern`, `--sample-random`, `--radius`, `--steps`, `--end-id`, `--ids`, `--ids-file`) to `FILE` atomically and exit without making HTTP requests. |

### Persistent TreeWalker & Auto-Expanding Frontier (`--index`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--walk` | `False` | Enable persistent BFS TreeWalker (enables graph link following and persists `frontier_queue` in `--index-out`). |
| `--auto-expand` | `False` | Automatically advance a persisted outward `+/-` Base-N cursor in `--index-out` on every run so you never manually bump `--radius`/`--steps`. |
| `--batch-size N` | `25` | Number of newly generated unseen IDs per `--auto-expand` wave. |
| `--max-waves N` | `1` | Maximum `--auto-expand` waves per invocation (`0` = unlimited until `--max-ids`, `--max-empty-streak`, or Ctrl-C). |
| `--max-depth N` | `3` | Maximum BFS link-following depth when `--walk` or `--follow-galleries` is active. |
| `--max-empty-streak N` | `0` | Stop auto-expansion early after `N` consecutive non-valid (`404`/`soft_404`/`empty`) probes (`0` = disabled). |

### Manual Identifier Generation & Discovery (`--index`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--alphabet ALPHABET` | `base62` | Preset name (`base62`, `base62-lower`, `base64url`, `base64-url`, `base36`, `base36-lower`, `base58`, `hex`, `digits`) or custom deduplicated character string (`len >= 2`). Auto-upgrades `base62` -> `base64url` if seed contains `-` or `_`. |
| `--steps STEPS` | `0` | Number of forward identifier steps from the seed ID (inclusive: `--steps 10` probes seed + 10 = 11 IDs). |
| `--radius RADIUS` | `0` | Symmetric `+/-` steps around the seed ID (`--radius 10` probes 21 IDs centered on seed). |
| `--end-id END_ID` | `None` | Inclusive end identifier for range crawling from the seed ID (supports ascending or descending order). |
| `--ids IDS` | `None` | Comma-separated explicit gallery IDs (e.g., `LpsJ7,LpsJ8,LpsK1`). |
| `--ids-file FILE` | `None` | Path to a newline-delimited IDs file (`#` comment lines and blank lines ignored). |
| `--pattern PATTERN` | `None` | Bracketed pattern expansion, e.g., `Lps[J-K][0-9]` or `Lps[J,K][7-9]`. |
| `--discover-from SOURCE` | `[]` | Repeatable hub URL or local HTML/JSON/text file to harvest high-entropy/CSPRNG album slugs from (`--index`). |
| `--sample-random N` | `0` | Generate `N` cryptographically random unseen IDs via `secrets.choice` (`--index` or `--emit-wordlist`). |
| `--force-sequential` | `False` | Override the `>= 48`-bit high-entropy CSPRNG guard and allow sequential stepping/`--auto-expand`. |
| `--max-ids MAX_IDS` | `10000` | Hard safety cap on total generated/queued IDs (prevents accidental combinatorial explosions). |
| `--follow-galleries` | `False` | Also queue and crawl same-host `/gallery/<id>` or `/a/<slug>` links discovered inside valid galleries (bounded by `--max-ids` and `--max-depth`). |

### External ATSCAN & Scrapy Delegates

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--atscan-dork QUERY` | `None` | Delegate search-engine dork seed harvesting to `atscan` (or `perl ./ATSCAN/atscan.pl`). Pass `'auto'` to derive `site:<host>/a/` or `site:<host>` from `-u`. |
| `--atscan-engine IDS` | `'1,2'` | Search engine IDs passed to ATSCAN `-m` flag. |
| `--atscan-level N` | `10` | Concurrency thread level passed to ATSCAN `--level`. |
| `--atscan-getlinks` | `False` | Pass `--getlinks` to ATSCAN to extract outbound links inside dorked pages. |
| `--atscan-brute FILE` | `None` | Delegate wordlist brute-force to ATSCAN using `FILE` as candidate wordlist; discovered URLs merge into results. |
| `--scrapy-crawl` | `False` | Delegate multi-hop link discovery to an ephemeral Scrapy spider (`scrapy runspider`) before indexing/scraping. |
| `--scrapy-depth N` | `2` | `DEPTH_LIMIT` for the ephemeral Scrapy spider. |

### Rate Limiting, Concurrency, Retries & Pagination

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--concurrency N` | `10` | Maximum concurrent gallery requests in `--index` mode (use `3`–`6` for polite crawling). |
| `--delay SECONDS` | `0.0` | Per-request polite delay in seconds before each gallery/page request in `--index` mode. |
| `--max-pages N` | `5` | Maximum pagination pages (`rel="next"` / Goonbox `pagination.last_page`) followed per valid gallery. |
| `--max-retries N` | `3` | Retry count on HTTP `429`, `502`, `503`, `504`, or transient transport failures. |
| `--retry-delay SECONDS` | `0.5` | Base exponential backoff delay (`base * 2**attempt + jitter`); respects numeric `Retry-After` headers (capped at `30s`). |
| `--timeout SECONDS` | `15.0` | Per-request HTTP timeout in seconds (applies to both `httpx` and stdlib fallback). |

### Target Filtering, Soft-404 Detection & Idempotent Output Persistence

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--target-type CHOICE` | `all` | Filter parsed/saved URLs: `all` (galleries + images), `albums` or `galleries` (only album/gallery URLs), or `images` (only individual image URLs). |
| `--no-string TEXT` | `[]` | Repeatable case-insensitive substring marking a zero-media `200 OK` response body or `<title>` as `soft_404`. |
| `--index-out FILE` | `None` | Path to write/merge the structured JSON site index (atomic write; **always merges** existing file unless `--overwrite` is set). |
| `--map-out FILE` | `None` | Path to write the Markdown site map table & gallery tree (atomic write). |
| `--resume` | `False` | Skip already-probed IDs present in an existing `--index-out` file without re-fetching them over the network. |
| `--overwrite` | `False` | Start a fresh `--index-out` instead of loading and merging existing records on disk. |
| `--checkpoint-every N` | `25` | Atomically checkpoint `--index-out` every `N` probed galleries during long crawls (`0` disables mid-crawl checkpoints). |
| `--store FILE` | `None` | Idempotently append newly discovered URLs to `FILE` (preserves existing order, skips duplicates, writes atomically). |

### Numeric Brute-Force (`--brute`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--min MIN` | auto (`1` or detected) | Minimum integer sequence value. |
| `--max MAX` | auto (`min+99` or `100`) | Maximum integer sequence value. |
| `--pad PAD` | auto (detected) | Zero-padding width (e.g., `3` formats `7` as `007`; automatically tries unpadded `7` on `404`/`403`). |

### HTTP Headers, Proxy Rotation, Auth & Post-Execution Integrations

| Flag | Default | Description |
| :--- | :--- | :--- |
| `-H 'Key: Value'`, `--header` | `[]` | Repeatable custom HTTP header (setting `Referer` disables automatic per-URL `Referer` injection). |
| `-A UA`, `--user-agent UA` | Chrome 131 UA | Override the default `User-Agent` header (disables `--random-agent` override). |
| `--random-agent` | `False` | Rotate `User-Agent` headers per request across modern Chrome, Firefox, and Safari browser profiles. |
| `--proxy URL` | `None` | Single upstream proxy URL (e.g., `http://127.0.0.1:8080`, `socks5://127.0.0.1:9050`, or `host:port`). |
| `--proxy-list FILE` | `None` | Path to a newline-delimited proxy list (`#` comments and blank lines ignored) for round-robin client rotation. |
| `--download` | `False` | Download discovered URLs via `gallery-dl` or `aria2c` (saved under `$XDG_DATA_HOME/akasha-enum/downloads` or `~/.local/share/akasha-enum/downloads`). |
| `--downloader BACKEND` | `auto` | Downloader backend for `--download`: `auto` (`gallery-dl` with `aria2c` fallback), `gallery-dl`, or `aria2c`. |
| `--browser` | `False` | Open discovered URLs in new tabs of the system default browser. |
| `--benchmark-workload N` | `0` (hidden) | Run the deterministic internal hot-path benchmark for `N` iterations and exit. |

## Identifier Alphabets & Pattern Syntax

### Built-in Alphabet Presets (`--alphabet`)

| Preset | Base | Character Order |
| :--- | :--- | :--- |
| `base62` *(default)* | 62 | `0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz` |
| `base62-lower` | 62 | `0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ` |
| `base64url` (`base64-url`) | 64 | `ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_` |
| `base36` | 36 | `0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ` |
| `base36-lower` | 36 | `0123456789abcdefghijklmnopqrstuvwxyz` |
| `base58` | 58 | `123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz` |
| `hex` | 16 | `0123456789abcdef` |
| `digits` | 10 | `0123456789` |

You can also pass any custom string (e.g., `--alphabet "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"`). Duplicate characters are automatically removed; at least 2 unique characters are required.

### Bracket Pattern Syntax (`--pattern`)

* Character ranges: `[J-K]`, `[0-9]`, `[a-f]` (ascending or descending).
* Comma-separated literals or ranges: `[7,8,9]`, `[A-C,0-2]`.
* Multiple groups expand as a deterministic Cartesian product: `Lps[J-K][7-9]` -> `LpsJ7`, `LpsJ8`, `LpsJ9`, `LpsK7`, `LpsK8`, `LpsK9`.
* `--ids`, `--ids-file`, `--pattern`, `--auto-expand`, `--sample-random`, and seed-based stepping (`--steps` / `--radius` / `--end-id`) can be combined in a single run; all generated IDs are deduplicated in deterministic order.

## Target-Type Filtering (`--target-type`)

| Value | Behavior in `--index` | Behavior in `--scrape` / `--brute` |
| :--- | :--- | :--- |
| `all` *(default)* | Collects both valid gallery/album URLs and extracted image URLs; Markdown map renders full gallery table + image tree. | Keeps all extracted/valid URLs. |
| `albums` / `galleries` | Collects **only** valid gallery/album URLs (zero individual images); Markdown map renders gallery table + gallery list without image sub-bullets. | Keeps only URLs whose path matches `/gallery/`, `/galleries/`, `/album/`, `/albums/`, `/a/`, `/g/`, `/set/`, `/sets/`, `/folder/`, `/folders/`, `/f/`. |
| `images` | Collects **only** individual image URLs (with Pixhost `tN.pixhost.to/thumbs/...` normalized to `imgN.pixhost.to/images/...` and Goonbox `original_url` resolved). | Keeps only direct image extensions (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.bmp`, `.svg`, `.avif`, `.tiff`, `.ico`), Pixhost thumbnails, and `/show/` or `/img/` viewer links. |

## Idempotent Saving, Resume & Output Schemas

### 1. Flat URL List (`--store FILE`) & Wordlist (`--emit-wordlist FILE`)

* `--store FILE` reads any existing file, preserves existing line order verbatim, deduplicates any pre-existing duplicates, and atomically appends only newly discovered URLs (`temp file + fsync + os.replace`). Re-running with identical results is a complete no-op (`Zero new URLs to append`).
* `--emit-wordlist FILE` writes generated candidate slugs atomically (`temp file + fsync + os.replace`) and exits immediately with status `0`.

### 2. JSON Site Index (`--index-out FILE`)

* **Always idempotent by default:** If `FILE` already exists, `scraper.py` loads and merges into it—even without `--resume`—so running separate batches never overwrites prior discoveries. Pass `--overwrite` only when you explicitly want a clean reset.
* **`--resume` behavior:** Skips network requests for any ID already recorded in `probed_ids`, while continuing from persisted `frontier_queue` (`--walk`) and `cursor` (`--auto-expand`).
* **Union-merge on re-crawl:** Re-probing an existing gallery merges `images`, `thumbnails`, `show_links`, and `child_galleries` as sorted deduplicated sets, keeps non-empty titles, and preserves `max(pages_crawled)`.
* **Response classifications:** Every probed ID is classified into one of `valid`, `not_found` (`404`/`410`), `soft_404` (`200` with built-in or `--no-string` not-found/removed markers and 0 media items), `empty` (`200` with 0 media items), `rate_limited` (`429`), or `error`.

```json
{
  "meta": {
    "schema_version": "1.0",
    "seed_url": "https://pixhost.to/gallery/LpsJ7",
    "template": "https://pixhost.to/gallery/{}",
    "alphabet": "base62",
    "target_type": "all",
    "keyspace": {
      "seed_id": "LpsJ7",
      "alphabet": "base62",
      "base": 62,
      "length": 5,
      "bits": 29.77,
      "is_high_entropy": false,
      "recommended_strategy": "sequential_or_auto_expand"
    },
    "created_at": "2026-12-02T05:00:00Z",
    "updated_at": "2026-12-02T05:15:00Z",
    "counts": {
      "probed": 25,
      "valid": 8,
      "not_found": 15,
      "soft_404": 2,
      "empty": 0,
      "rate_limited": 0,
      "error": 0,
      "total_assets": 64
    }
  },
  "cursor": {
    "seed_id": "LpsJ7",
    "seed_num": 318940125,
    "lo": 318940113,
    "hi": 318940137,
    "alphabet": "base62",
    "width": 5,
    "waves_completed": 1
  },
  "frontier_queue": [
    {"id": "LpsK2", "url": "https://pixhost.to/gallery/LpsK2", "depth": 1}
  ],
  "probed_ids": ["LpsJ7", "LpsJ8", "LpsJ6"],
  "galleries": {
    "LpsJ7": {
      "id": "LpsJ7",
      "url": "https://pixhost.to/gallery/LpsJ7",
      "final_url": "https://pixhost.to/gallery/LpsJ7",
      "status_code": 200,
      "classification": "valid",
      "reason": "ok",
      "title": "Gallery J7",
      "pages_crawled": 2,
      "item_count": 2,
      "images": [
        "https://img3.pixhost.to/images/1/p1.jpg",
        "https://img3.pixhost.to/images/1/p2.jpg"
      ],
      "thumbnails": [
        "https://t3.pixhost.to/thumbs/1/p1.jpg",
        "https://t3.pixhost.to/thumbs/1/p2.jpg"
      ],
      "show_links": [
        "https://pixhost.to/show/1/p1.jpg",
        "https://pixhost.to/show/1/p2.jpg"
      ],
      "child_galleries": ["https://pixhost.to/gallery/LpsK2"],
      "content_sha256": "...",
      "probed_at": "2026-12-02T05:15:00Z"
    }
  }
}
```

### 3. Markdown Site Map (`--map-out FILE`)

* Atomically renders a summary header (seed, template, alphabet, target filter, counts), a Markdown table of all valid galleries (`ID | Title | Items | Pages | URL`), and a hierarchical Gallery Tree (omitting individual image sub-bullets when `--target-type albums` is active).

## HTTP Transport, Proxy Rotation, Retries & WAF Handling

* **Multi-proxy client pool (`--proxy` / `--proxy-list`):** Instantiates a dedicated async client per proxy (`httpx.AsyncClient(proxy=...)` when `httpx` is installed, or `_StdlibAsyncClient` with `urllib.request.ProxyHandler` + `CookieJar` on stdlib) and rotates round-robin across requests and retries.
* **Per-request User-Agent rotation (`--random-agent`):** Rotates `User-Agent` across modern desktop browser profiles on every request unless an explicit `-A` or `-H User-Agent:` header is set.
* **Pre-flight cookie acquisition:** Before probing, `scraper.py` issues a single pre-flight `GET` to the target origin (`https://<host>/`) to establish session cookies in the shared `httpx` or `CookieJar` session.
* **Streamed Range probing (`--brute`):** Uses `GET` with `Range: bytes=0-8192` and browser-aligned `Sec-Fetch-*` / `Sec-Ch-Ua*` headers plus dynamic `Referer` injection.
* **Retry & backoff (`--index` / `--scrape`):** Retries `429`, `502`, `503`, `504`, and transport faults up to `--max-retries` times across rotating proxies, honoring numeric `Retry-After` headers (capped at `30s`) with jittered exponential backoff.
* **Pixhost normalization:** Automatically converts `https://t<N>.pixhost.to/thumbs/<path>` URLs into full-resolution `https://img<N>.pixhost.to/images/<path>` URLs while keeping `/show/` viewer pages cleanly separated from direct image files.

## Interactive Console Menu (`--menu`)

Running `python3 scraper.py --menu` (or `python3 scraper.py` with no arguments in an interactive TTY) launches a guided prompt supporting:

1. **Recursive DOM Extraction (Scrape)**
2. **Sequence Brute-Force (Zero-padded numeric enumeration)**
3. **Gallery Site-Index Crawl (Alphanumeric / Base62 / Pattern / TreeWalker / Goonbox map)**

It also prompts for the target filter (`all` / `albums` / `images`), User-Agent rotation (`--random-agent`), optional proxy list file (`--proxy-list`), optional ATSCAN dork (`--atscan-dork`), optional Scrapy pre-crawl (`--scrapy-crawl`), custom soft-404 string markers (`--no-string`), TreeWalker (`--walk`) / auto-expand (`--auto-expand`) options, detects multi-token numeric slots or gallery/Goonbox seed IDs automatically, and offers interactive post-run storage (`--store`), download (`--download`), and browser launch prompts.

## Environment & XDG Directories

| Variable | Default Fallback | Purpose |
| :--- | :--- | :--- |
| `XDG_DATA_HOME` | `~/.local/share/akasha-enum` | Parent directory for `downloads/` used by `--download` (`gallery-dl` / `aria2c`). |
| `XDG_CACHE_HOME` | `~/.cache/akasha-enum` | Parent directory for `enum.log`. |

## Testing & Benchmarking

```bash
# Run the full isolated unit + local HTTP mock server E2E test suite
python3 -B -m unittest -v test_scraper.py

# Run the deterministic hot-path benchmark
python3 -B scraper.py --benchmark-workload 5000
```
