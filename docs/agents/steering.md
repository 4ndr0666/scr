# Steering — 4ndr0666/scr

Root `AGENTS.md` remains active and untouched. This file records `4ndr0neering-v12` skill routing, verification posture, and UI/delivery baselines for `4ndr0666/scr`.

## Agent skills

- **Framework:** `4ndr0neering-v12` (Guided Engineering Chimera)
- **Issue tracker:** `docs/agents/issue-tracker.md` — Local Markdown (`.scratch/<feature-slug>/`)
- **Triage labels:** `docs/agents/triage-labels.md` — 5 canonical roles (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`)
- **Domain docs:** `docs/agents/domain.md` — Single-context (`GLOSSARY.md` + `docs/adr/` at repo root, created lazily)
- **Triage & Verification:** 3-Path Triage (`Spike` | `Bounded` | `Architectural`); Verification Tiers `T0`–`T3`; Voluntary `PRG` enabled on all `T1`–`T3` deliveries and security/CI/release `T0` edits
- **UI Parity Baseline:** `3lectric6lass` v1.3 (Gate 5 TUI parity for CLI/`dialog` surfaces; Gates 1–4 for any web/GUI surfaces; Font Delivery Mode B `JetBrains Mono` fallback)
- **Dynamic-Build Guard:** No generated root `README.md`; preserve leaf Makefiles under `install/scrapy/` and `suckless/`
- **Shell Test Matrix:** Run `4ndr0service` runtime proofs under both clean env and host-exported `PYENV_ROOT`, `PIPX_HOME`, `PIPX_BIN_DIR`, and `XDG_*`
- **Repo Hygiene Delegation:** Delegate GitHub community-health, CodeQL, Dependabot, rulesets, and live audits to `gh 4ndr0repo` (`scaffold` / `harden` / `audit`)
- **Shellcheck & Bash Patching:** Use raw strings (`r'''...'''`) or quoted heredocs when emitting Bash from Python, assert on every captured test output variable (zero unused `*_out`), and treat host `shellcheck -S warning` as a mandatory pre-push gate when the sandbox lacks `shellcheck`
- **4ndr0service Test Fixtures:** `common.sh:90` unconditionally sets `CONFIG_FILE="${XDG_CONFIG_HOME}/4ndr0service/config.json"` on source; stage test configs at that XDG path instead of exporting `CONFIG_FILE`
- **Handoff Base Hygiene:** Push local `main` commits (including `GLOSSARY.md` and `docs/adr/*`) before opening a fresh execution window so patches base cleanly on `origin/main`
