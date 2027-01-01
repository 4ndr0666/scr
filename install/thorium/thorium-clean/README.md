# Thorium-tmp

## Minimal, `/tmp`-backed ephemeral launcher (`thorium-tmp`) that surfs anywhere, accepts arbitrary URLs or extra Chromium flags via `"$@"`, runs multiple concurrent instances without colliding on `SingletonLock`, and wipes its directory on exit while staying Turnstile-safe.

### Key Constraints vs. Your Old `mini_profile` Command

* **No `--incognito` by default:** Because `TMP_PROF` is nuked completely on exit, you already get zero persistence—without Incognito's stricter third-party cookie/storage blocks that trip Turnstile and OAuth flows. If you still want Incognito on a given run, pass it directly (`thorium-tmp --incognito`).
* **100 MB `tmpfs` cache cap (`--disk-cache-size`):** Since Arch mounts `/tmp` in RAM, capping the disk cache keeps long throwaway surfing sessions from eating memory.
* **Single `--disable-features=` switch:** All disabled features are comma-separated in one argument so Chromium doesn't silently discard earlier entries, while GPU, WebGL, sandbox, and web-security stay enabled for general web browsing and Turnstile compatibility.

### Install & Verify

```zsh
install -Dm755 thorium-tmp ~/.local/bin/thorium-tmp
thorium-tmp

```

* **Verification:** Surf to https://turnstile-demo.pages.dev (or any site) and confirm a valid token prints; close the window and run `ls -d /tmp/thorium-tmp.* 2>/dev/null` to confirm zero leftover profile directories.
