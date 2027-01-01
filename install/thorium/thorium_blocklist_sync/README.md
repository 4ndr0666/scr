# `thorium-blocklist-sync`

Idempotent, backup-first Zsh utility that bulk-merges or selectively prunes curated telemetry, analytics, beacon, and ad-network wildcard rules directly inside Thorium/Chromium's DevTools `networkBlockedPatterns` (`Preferences`).

Built for **Chromium 138** (`Network.setBlockedURLs` legacy `*` wildcard matcher) to avoid manual UI entry while preserving custom rules, manual rule toggles, and profile integrity.

## Requirements

* `zsh`
* `jq`
* `pgrep` (`procps-ng`)
* GNU coreutils (`sha256sum`, `mktemp`, `cp`, `mv`, `chmod`, `date`)

## Installation

Place the script in your `PATH` (e.g. `~/.local/bin/thorium-blocklist-sync`) and make it executable:

```zsh
chmod +x ~/.local/bin/thorium-blocklist-sync
```

## Usage

**Close all Thorium instances first.** Chromium flushes in-memory `Preferences` on exit and will overwrite disk edits if the browser is still running. The script enforces this via `pgrep` and aborts if Thorium is active.

### Sync (Add Managed Rules)

```zsh
# Default sync (Tiers 1-3, Default profile)
thorium-blocklist-sync

# Include Tier 4 (attribution, identity graphs, feature flags, chat widgets)
INCLUDE_TIER4=1 thorium-blocklist-sync

# Include Tier 5 (CMP / consent gatekeepers; higher breakage risk)
INCLUDE_TIER5=1 thorium-blocklist-sync

# Both opt-in tiers on a non-default profile (check Profile Path in chrome://version)
INCLUDE_TIER4=1 INCLUDE_TIER5=1 thorium-blocklist-sync "$HOME/.config/thorium/Profile 1/Preferences"
```

### Prune / Uninstall (Remove Managed Rules Only)

Pruning removes **only** patterns managed by the selected tier(s) and leaves any custom rules you added manually untouched. If pruning leaves zero rules remaining, `requestBlockingEnabled` is automatically set to `"false"`; otherwise its existing state is preserved.

```zsh
# Remove Tiers 1-3 only (alias: --uninstall)
thorium-blocklist-sync --prune

# Remove Tiers 1-4
INCLUDE_TIER4=1 thorium-blocklist-sync --prune

# Remove all managed patterns across Tiers 1-5 (preserves custom user rules)
thorium-blocklist-sync --prune-all

# Prune a non-default profile
thorium-blocklist-sync --prune-all "$HOME/.config/thorium/Profile 1/Preferences"
```

## Options & Environment Variables

| Option / Variable | Default | Description |
| :--- | :--- | :--- |
| `--sync` | *(default)* | Merge selected tiers into `Preferences` and enable `requestBlockingEnabled`. |
| `--prune`, `--uninstall` | — | Remove managed patterns for the selected tiers while preserving custom rules. |
| `--prune-all` | — | Remove all managed patterns across Tiers 1–5 while preserving custom rules. |
| `-h`, `--help` | — | Print usage summary and exit. |
| `$1` (`PREFS_PATH`) | `$HOME/.config/thorium/Default/Preferences` | Path to the target Chromium/Thorium `Preferences` JSON file. |
| `INCLUDE_TIER4` | `0` | Set to `1` to include Tier 4 in `--sync` or `--prune`. |
| `INCLUDE_TIER5` | `0` | Set to `1` to include Tier 5 in `--sync` or `--prune`. |

## Pattern Tiers

* **Tiers 1–3 (Enabled by default):** Analytics & tag managers, beacons / RUM / error ingest / session replay, and ad networks / RTB / header bidding.
* **Tier 4 (Opt-in):** Attribution SDKs, identity graphs, feature-flag providers (`launchdarkly`, `split.io`, `statsig`), and chat widgets.
* **Tier 5 (Opt-in):** Consent management platforms (`onetrust`, `cookiebot`, `didomi`, etc.).

### Explicitly Excluded Patterns

Broad substring tokens (`*ad*`, `*log*`, `*event*`, `*pixel*`, `*track*`, `*tag*`, `*stat*`, `*metric*`, `*ping*`) and anti-bot/auth paths (`*cdn-cgi*`, `*challenges.cloudflare.com*`, `*turnstile*`, `*captcha*`) are intentionally omitted to prevent false positives on `/upload`, `/login`, media tracks, and challenge verification frames.

## Safety & Invariants

* **Running-Process Guard:** Aborts immediately if `thorium-browser` is running.
* **Fail-Closed Schema Check:** Verifies `devtools.preferences.networkBlockedPatterns` decodes from a JSON string into a JSON array before touching disk.
* **Idempotent `NOOP`:** Re-running `--sync` when all selected patterns are present (or `--prune` when none are present) exits `0` without rewriting `Preferences` or creating redundant backups.
* **Automatic Timestamped Backup:** Creates `${PREFS}.bak.YYYYMMDD-HHMMSS` via `cp -a` only when a mutation is required.
* **Manual Toggle & Custom Rule Preservation:** Existing entries (whether `enabled: true` or `enabled: false`) are never overwritten on `--sync`, and custom user-authored rules are never removed on `--prune` / `--prune-all`.
* **Atomic Swap & Count Verification:** Writes compact JSON (`jq -c`) to a temp file, verifies the exact post-operation rule count (`before + delta` on sync, `before - delta` on prune), preserves file permissions (`chmod --reference`), and atomically replaces `Preferences`.

## Engine Caveats (Chromium 138)

* **Wildcard Syntax:** Only `*` expands. Regex, character classes, and brace globs are not supported on Chromium 138.
* **DevTools-Attached Scope:** `networkBlockedPatterns` is enforced via CDP `Network.setBlockedURLs` only while DevTools is open on the target tab. For always-on blocking without DevTools attached, use uBlock Origin custom filters, an MV3 `declarativeNetRequest` ruleset, or Chromium's `URLBlocklist` policy.

## Verification & Rollback

### Verify Active Rules on Disk

```zsh
jq -r '.devtools.preferences.networkBlockedPatterns | fromjson | length' \
  ~/.config/thorium/Default/Preferences
```

### Restore from Automatic Backup

Close Thorium, then restore the desired timestamped backup printed during the sync or prune:

```zsh
cp -a -- ~/.config/thorium/Default/Preferences.bak.YYYYMMDD-HHMMSS \
  ~/.config/thorium/Default/Preferences
```