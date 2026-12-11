use serde::Serialize;

/// High-level categories for the `linutil`-style 4ndr0tools Phase 1 task registry.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskCategory {
    Services,
    PythonHive,
    PacmanAur,
    Cleanup,
    AuditAndSystemd,
    ConfigAndPlugins,
}

impl TaskCategory {
    pub fn label(self) -> &'static str {
        match self {
            Self::Services => "Optimization Services",
            Self::PythonHive => "Python Hive (Ascension)",
            Self::PacmanAur => "Pacman & AUR (4ndr0pac)",
            Self::Cleanup => "Deep Clean & Prunesys",
            Self::AuditAndSystemd => "Audit & Systemd",
            Self::ConfigAndPlugins => "Config & Plugins",
        }
    }

    pub fn all() -> &'static [Self] {
        &[
            Self::Services,
            Self::PythonHive,
            Self::PacmanAur,
            Self::Cleanup,
            Self::AuditAndSystemd,
            Self::ConfigAndPlugins,
        ]
    }
}

/// Risk classification surfaced in TUI/CLI badges and confirmation modals.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskSafety {
    ReadOnly,
    Mutating,
    Destructive,
}

impl TaskSafety {
    pub fn badge(self) -> &'static str {
        match self {
            Self::ReadOnly => "SAFE",
            Self::Mutating => "MUTATING",
            Self::Destructive => "DESTRUCTIVE",
        }
    }
}

/// Declarative metadata for every operational vector in `4ndr0service-rs`.
#[derive(Debug, Clone, Serialize)]
pub struct TaskDescriptor {
    pub id: &'static str,
    pub name: &'static str,
    pub category: TaskCategory,
    pub safety: TaskSafety,
    pub summary: &'static str,
    pub requires_arg: Option<&'static str>,
}

/// Canonical catalog of all 26 operational tasks in Phase 1 (`4ndr0service-rs`).
pub fn canonical_tasks() -> Vec<TaskDescriptor> {
    vec![
        TaskDescriptor {
            id: "svc.all",
            name: "Run All Optimization Services (Sequential)",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Run all optimization services sequentially in recoverable mode (go, ruby, cargo, node/nvm, meson, python, electron, venv) and mark .scr_dirty.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.parallel",
            name: "Run Parallel Services (Go, Ruby, Cargo)",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Execute independent non-conflicting ecosystems (go, ruby, cargo) concurrently via scoped threads and mark .scr_dirty.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.go",
            name: "Go Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Ensure Go toolchain, align GOPATH/GOMODCACHE, sync go_tools, prune build cache.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.ruby",
            name: "Ruby Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Ensure Ruby, align X.Y.0 GEM_HOME, sync ruby_gems (--no-document), run gem cleanup.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.cargo",
            name: "Cargo Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Ensure rustup/stable, age-prune registry index (>7d) & cache (>30d), delta-sync cargo_tools.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.node",
            name: "Node.js Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Run NVM prerequisite, refresh corepack shims, sync npm_global_packages (skipping yarn/pnpm), prune pnpm store.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.nvm",
            name: "NVM Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Sanitize ~/.npmrc & env conflicts, install/activate NVM, align configured node_version.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.meson",
            name: "Meson Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Ensure meson & ninja via pacman, surgically purge .ninja_log and .ninja_deps under XDG_CACHE_HOME.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.python",
            name: "Python Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Bootstrap pyenv, enforce Ghost Link, run Ghost Exorcism, repair pipx shebang, sync python_tools.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.electron",
            name: "Electron Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Deploy electron + electron_tools into NVM sector, check unprivileged_userns_clone, scrub >7d cache.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "svc.venv",
            name: "Venv Optimization",
            category: TaskCategory::Services,
            safety: TaskSafety::Mutating,
            summary: "Guard against pre-release Python, update Main Hive pip, Nuclear Amputation for pipx metadata, scrub GPUCache/Code Cache.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "hive.sync",
            name: "Sync Python Hive & Ghost Links",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Mutating,
            summary: "Liquidate --site-packages/.venv anomalies, restore Ghost Link, and run Ghost Exorcism.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "hive.inject",
            name: "Install Isolated Python Tool",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Mutating,
            summary: "Create isolated Hive venv for a package, install it, and bridge binary into ~/.local/bin.",
            requires_arg: Some("package_name"),
        },
        TaskDescriptor {
            id: "hive.eject",
            name: "Remove Isolated Python Tool",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Destructive,
            summary: "Remove Hive venv, unlink ~/.local/bin Ghost Link if owned, and prune from config.json.",
            requires_arg: Some("package_name"),
        },
        TaskDescriptor {
            id: "hive.list",
            name: "List Injected Hive Tools",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::ReadOnly,
            summary: "Display all registered config.json tools (present + link status, orphaned) and untracked live venvs.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "hive.clean_ghosts",
            name: "Clean Pip Ghost Artifacts",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Mutating,
            summary: "Detect and exorcise ~irtual*, -irtual*, *virtualenvondemand*, *virtualenv-tools3* ghosts.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "hive.adopt",
            name: "Adopt Untracked Hive Tool",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Mutating,
            summary: "Register an untracked live VENV_HOME tool into config.json and bridge its ~/.local/bin Ghost Link.",
            requires_arg: Some("package_name"),
        },
        TaskDescriptor {
            id: "hive.prune_orphan",
            name: "Prune Orphaned Hive Entry",
            category: TaskCategory::PythonHive,
            safety: TaskSafety::Mutating,
            summary: "Remove an orphaned python_tools entry (missing venv) from config.json atomically.",
            requires_arg: Some("package_name"),
        },
        TaskDescriptor {
            id: "pac.analyze",
            name: "4ndr0pac: System Analyze (Read-Only)",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 's': read-only health report (updates, orphans, disks, failed units).",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.news",
            name: "4ndr0pac: Arch Linux News",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 'news': fetch latest Arch Linux news advisories.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.list_aur",
            name: "4ndr0pac: List AUR & Manual Packages",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 'n': list all manually installed and AUR packages.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.by_size",
            name: "4ndr0pac: Packages by Size",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 'x': list installed packages sorted by install size.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.info",
            name: "4ndr0pac: Package Info",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 'p <pkg>': detailed repository/local info for a package.",
            requires_arg: Some("package_name"),
        },
        TaskDescriptor {
            id: "pac.find_file",
            name: "4ndr0pac: Find File Owner",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::ReadOnly,
            summary: "Orchestrate 4ndr0pac.sh 'f <path>': identify which package owns a filesystem path.",
            requires_arg: Some("file_path"),
        },
        TaskDescriptor {
            id: "pac.update",
            name: "4ndr0pac: Update System (Pacman + AUR)",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::Mutating,
            summary: "Orchestrate 4ndr0pac.sh 'u': full system & AUR update plus snap/flatpak refresh.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.maintain",
            name: "4ndr0pac: Maintain System & Mirrors",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::Mutating,
            summary: "Orchestrate 4ndr0pac.sh 'm': clear stale db.lck/.part, rank mirrors, -Syyuu, repair flatpaks.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.fix",
            name: "4ndr0pac: Fix Pacman/Keyring Errors",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::Mutating,
            summary: "Orchestrate 4ndr0pac.sh 'z': repair mirrors, DB lock, keyring, GPG, and update failures.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.cleanup",
            name: "4ndr0pac: Deep Package & Cache Cleanup",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::Destructive,
            summary: "Orchestrate 4ndr0pac.sh 'k': deep cleanup of package cache, orphans, logs (pacman.log kept), trash.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "pac.ui",
            name: "4ndr0pac: Launch Interactive UI",
            category: TaskCategory::PacmanAur,
            safety: TaskSafety::Mutating,
            summary: "Suspend TUI cleanly and hand off to the modular 4ndr0pac interactive frontend/menu, returning on exit.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "cleanup.purge",
            name: "Deep Clean (Purge Matrix)",
            category: TaskCategory::Cleanup,
            safety: TaskSafety::Destructive,
            summary: "Sterilize hive anomalies, prune broken BIN_DIR symlinks, rebuild dead Python AUR orphans, liquidate __pycache__.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "cleanup.prunesys",
            name: "Unified System Cache Prune (prunesys)",
            category: TaskCategory::Cleanup,
            safety: TaskSafety::Mutating,
            summary: "Non-destructive 6-ecosystem cache prune: Node/Yarn/NPM, Cargo, Ruby/Bundler, Go, Docker/Podman, Python.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "audit.full",
            name: "Audit / Verification",
            category: TaskCategory::AuditAndSystemd,
            safety: TaskSafety::ReadOnly,
            summary: "Run full audit: offensive hives, required_env, directory_vars, tools, systemd bus/timer, auditd rules, pacman dupes.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "systemd.install",
            name: "Install Systemd Maintenance Timer",
            category: TaskCategory::AuditAndSystemd,
            safety: TaskSafety::Mutating,
            summary: "Deploy patched env_maintenance.service & .timer to ~/.config/systemd/user, reload, enable --now, provision auditd.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "systemd.uninstall",
            name: "Uninstall Systemd Timer & Auditd Rules",
            category: TaskCategory::AuditAndSystemd,
            safety: TaskSafety::Destructive,
            summary: "Disable and remove user systemd units, lock files, and /etc/audit/rules.d/4ndr0service.rules.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "config.show",
            name: "Show Active Config & XDG Paths",
            category: TaskCategory::ConfigAndPlugins,
            safety: TaskSafety::ReadOnly,
            summary: "Display resolved ~/.config/4ndr0service/config.json path, XDG directories, editor, versions, and tool counts.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "config.init",
            name: "Ensure / Initialize config.json",
            category: TaskCategory::ConfigAndPlugins,
            safety: TaskSafety::Mutating,
            summary: "Create ~/.config/4ndr0service/config.json and XDG directories if missing (idempotent; preserves valid config).",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "config.edit",
            name: "Interactive Config Editor",
            category: TaskCategory::ConfigAndPlugins,
            safety: TaskSafety::Mutating,
            summary: "Open native in-TUI interactive config editor (edit scalars & tool lists, atomic save + live reload; Shift+E for $EDITOR).",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "config.reset",
            name: "Reset config.json to Defaults",
            category: TaskCategory::ConfigAndPlugins,
            safety: TaskSafety::Destructive,
            summary: "Atomically overwrite ~/.config/4ndr0service/config.json with freshly detected default values.",
            requires_arg: None,
        },
        TaskDescriptor {
            id: "plugin.scr_aliases",
            name: "Index SCR Zsh Tool Aliases",
            category: TaskCategory::ConfigAndPlugins,
            safety: TaskSafety::Mutating,
            summary: "Generate collision-safe Zsh alias manifest for custom SCR executables (hyphen/underscore, not on PATH).",
            requires_arg: None,
        },
    ]
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn canonical_registry_has_unique_ids_and_full_coverage() {
        let tasks = canonical_tasks();
        assert_eq!(tasks.len(), 39);
        let ids: HashSet<&str> = tasks.iter().map(|t| t.id).collect();
        assert_eq!(ids.len(), tasks.len());
    }
}
