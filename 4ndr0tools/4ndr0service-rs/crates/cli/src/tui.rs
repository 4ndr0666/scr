use std::io::{self, Write};
use std::process::{Command, Stdio};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::thread;
use std::time::{Duration, Instant};

use crossterm::event::{
    self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEventKind, KeyModifiers,
    MouseButton, MouseEvent, MouseEventKind,
};
use crossterm::execute;
use crossterm::terminal::{
    disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen,
};
use ndr0service_core::config::SuiteConfig;
use ndr0service_core::context::SuiteContext;
use ndr0service_core::error::{Result, ServiceError};
use ndr0service_core::execute_task_by_id;
use ndr0service_core::hive::{
    adopt_hive_tool, prune_orphaned_hive_tool, scan_hive_inventory, HiveInventory,
};
use ndr0service_core::registry::{canonical_tasks, TaskCategory, TaskDescriptor, TaskSafety};
use ndr0service_core::ui::{CYAN_256, ORANGE_256, RED_256};
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{
    Block, Borders, Clear, List, ListItem, ListState, Paragraph, Scrollbar, ScrollbarOrientation,
    ScrollbarState, Wrap,
};
use ratatui::{Frame, Terminal};

const SPINNER_FRAMES: &[&str] = &["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FocusPane {
    Categories,
    Tasks,
    Output,
}

impl FocusPane {
    fn next(self) -> Self {
        match self {
            Self::Categories => Self::Tasks,
            Self::Tasks => Self::Output,
            Self::Output => Self::Categories,
        }
    }

    fn prev(self) -> Self {
        match self {
            Self::Categories => Self::Output,
            Self::Tasks => Self::Categories,
            Self::Output => Self::Tasks,
        }
    }
}

#[derive(Debug, Clone, Copy, Default)]
struct UiLayoutRects {
    categories: Rect,
    tasks: Rect,
    details: Rect,
    output: Rect,
    output_inner_width: usize,
    output_inner_height: usize,
}

fn rect_contains(rect: Rect, col: u16, row: u16) -> bool {
    col >= rect.x
        && col < rect.x.saturating_add(rect.width)
        && row >= rect.y
        && row < rect.y.saturating_add(rect.height)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ConfigFieldId {
    SettingsEditor,
    PythonVersion,
    NodeVersion,
    PythonTools,
    GoTools,
    RubyGems,
    CargoTools,
    NpmGlobalPackages,
    ElectronTools,
    VenvPipxPackages,
    OffensiveHives,
    Tools,
    RequiredEnv,
    DirectoryVars,
    AuditKeywords,
}

impl ConfigFieldId {
    const ALL: &'static [Self] = &[
        Self::SettingsEditor,
        Self::PythonVersion,
        Self::NodeVersion,
        Self::PythonTools,
        Self::GoTools,
        Self::RubyGems,
        Self::CargoTools,
        Self::NpmGlobalPackages,
        Self::ElectronTools,
        Self::VenvPipxPackages,
        Self::OffensiveHives,
        Self::Tools,
        Self::RequiredEnv,
        Self::DirectoryVars,
        Self::AuditKeywords,
    ];

    fn key(self) -> &'static str {
        match self {
            Self::SettingsEditor => "settings_editor",
            Self::PythonVersion => "python_version",
            Self::NodeVersion => "node_version",
            Self::PythonTools => "python_tools",
            Self::GoTools => "go_tools",
            Self::RubyGems => "ruby_gems",
            Self::CargoTools => "cargo_tools",
            Self::NpmGlobalPackages => "npm_global_packages",
            Self::ElectronTools => "electron_tools",
            Self::VenvPipxPackages => "venv_pipx_packages",
            Self::OffensiveHives => "offensive_hives",
            Self::Tools => "tools",
            Self::RequiredEnv => "required_env",
            Self::DirectoryVars => "directory_vars",
            Self::AuditKeywords => "audit_keywords",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::SettingsEditor => "Settings Editor",
            Self::PythonVersion => "Python Version",
            Self::NodeVersion => "Node Version",
            Self::PythonTools => "Python Hive Tools",
            Self::GoTools => "Go Tools",
            Self::RubyGems => "Ruby Gems",
            Self::CargoTools => "Cargo Tools",
            Self::NpmGlobalPackages => "NPM Global Packages",
            Self::ElectronTools => "Electron Tools",
            Self::VenvPipxPackages => "Venv / Pipx Packages",
            Self::OffensiveHives => "Offensive Hives",
            Self::Tools => "Core Checked Tools",
            Self::RequiredEnv => "Required Env Vars",
            Self::DirectoryVars => "Directory Env Vars",
            Self::AuditKeywords => "Auditd Keywords",
        }
    }

    fn description(self) -> &'static str {
        match self {
            Self::SettingsEditor => "Fallback external terminal editor (used only on Shift+E).",
            Self::PythonVersion => "Target Python version managed by pyenv / Main Hive.",
            Self::NodeVersion => "Target Node.js version managed by NVM (e.g. lts/* or 22.11.0).",
            Self::PythonTools => "Isolated Python CLI tools tracked under VENV_HOME.",
            Self::GoTools => "Go module binaries installed via go install.",
            Self::RubyGems => "Ruby gems maintained by the Ruby optimization service.",
            Self::CargoTools => "Cargo subcommands / binaries maintained by cargo install.",
            Self::NpmGlobalPackages => {
                "Global Node packages maintained inside the active NVM sector."
            }
            Self::ElectronTools => "Electron tooling installed in the NVM sector.",
            Self::VenvPipxPackages => "Packages verified in the pipx / Main Hive venv.",
            Self::OffensiveHives => "Legacy/forbidden venv paths flagged by audit.full.",
            Self::Tools => "Required host executables verified during audit.full.",
            Self::RequiredEnv => "Required environment variables verified during audit.full.",
            Self::DirectoryVars => "Environment variables whose directories must exist.",
            Self::AuditKeywords => "Auditd rule keys verified in /etc/audit/rules.d/.",
        }
    }

    fn is_scalar(self) -> bool {
        matches!(
            self,
            Self::SettingsEditor | Self::PythonVersion | Self::NodeVersion
        )
    }

    fn get_scalar(self, cfg: &SuiteConfig) -> Option<&str> {
        match self {
            Self::SettingsEditor => Some(&cfg.settings_editor),
            Self::PythonVersion => Some(&cfg.python_version),
            Self::NodeVersion => Some(&cfg.node_version),
            _ => None,
        }
    }

    fn set_scalar(self, cfg: &mut SuiteConfig, value: String) -> bool {
        match self {
            Self::SettingsEditor => {
                cfg.settings_editor = value;
                true
            }
            Self::PythonVersion => {
                cfg.python_version = value;
                true
            }
            Self::NodeVersion => {
                cfg.node_version = value;
                true
            }
            _ => false,
        }
    }

    fn get_list(self, cfg: &SuiteConfig) -> Option<&[String]> {
        match self {
            Self::PythonTools => Some(&cfg.python_tools),
            Self::GoTools => Some(&cfg.go_tools),
            Self::RubyGems => Some(&cfg.ruby_gems),
            Self::CargoTools => Some(&cfg.cargo_tools),
            Self::NpmGlobalPackages => Some(&cfg.npm_global_packages),
            Self::ElectronTools => Some(&cfg.electron_tools),
            Self::VenvPipxPackages => Some(&cfg.venv_pipx_packages),
            Self::OffensiveHives => Some(&cfg.offensive_hives),
            Self::Tools => Some(&cfg.tools),
            Self::RequiredEnv => Some(&cfg.required_env),
            Self::DirectoryVars => Some(&cfg.directory_vars),
            Self::AuditKeywords => Some(&cfg.audit_keywords),
            _ => None,
        }
    }

    fn get_list_mut(self, cfg: &mut SuiteConfig) -> Option<&mut Vec<String>> {
        match self {
            Self::PythonTools => Some(&mut cfg.python_tools),
            Self::GoTools => Some(&mut cfg.go_tools),
            Self::RubyGems => Some(&mut cfg.ruby_gems),
            Self::CargoTools => Some(&mut cfg.cargo_tools),
            Self::NpmGlobalPackages => Some(&mut cfg.npm_global_packages),
            Self::ElectronTools => Some(&mut cfg.electron_tools),
            Self::VenvPipxPackages => Some(&mut cfg.venv_pipx_packages),
            Self::OffensiveHives => Some(&mut cfg.offensive_hives),
            Self::Tools => Some(&mut cfg.tools),
            Self::RequiredEnv => Some(&mut cfg.required_env),
            Self::DirectoryVars => Some(&mut cfg.directory_vars),
            Self::AuditKeywords => Some(&mut cfg.audit_keywords),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum ConfigInputMode {
    EditScalar { buffer: String },
    AddListItem { buffer: String },
    EditListItem { index: usize, buffer: String },
}

#[derive(Debug, Clone)]
struct ConfigEditorState {
    draft: SuiteConfig,
    field_idx: usize,
    item_idx: usize,
    focus_items: bool,
    input: Option<ConfigInputMode>,
    dirty: bool,
    notice: String,
}

impl ConfigEditorState {
    fn new(config: SuiteConfig) -> Self {
        Self {
            draft: config,
            field_idx: 0,
            item_idx: 0,
            focus_items: false,
            input: None,
            dirty: false,
            notice: "Enter/e: edit | a: add item | d: delete item | s: save | r: revert | E: $EDITOR | Esc: close"
                .into(),
        }
    }

    fn current_field(&self) -> ConfigFieldId {
        ConfigFieldId::ALL
            .get(self.field_idx)
            .copied()
            .unwrap_or(ConfigFieldId::SettingsEditor)
    }

    fn clamp_item_idx(&mut self) {
        let len = self
            .current_field()
            .get_list(&self.draft)
            .map_or(0, <[String]>::len);
        if len == 0 {
            self.item_idx = 0;
        } else if self.item_idx >= len {
            self.item_idx = len - 1;
        }
    }

    fn start_edit(&mut self) {
        let field = self.current_field();
        if let Some(val) = field.get_scalar(&self.draft) {
            self.input = Some(ConfigInputMode::EditScalar {
                buffer: val.to_string(),
            });
            self.notice = format!("Editing '{}' — Enter to apply, Esc to cancel.", field.key());
        } else if let Some(items) = field.get_list(&self.draft) {
            if let Some(existing) = items.get(self.item_idx) {
                self.input = Some(ConfigInputMode::EditListItem {
                    index: self.item_idx,
                    buffer: existing.clone(),
                });
                self.notice = format!(
                    "Editing {}[{}] — Enter to apply, Esc to cancel.",
                    field.key(),
                    self.item_idx
                );
            } else {
                self.start_add_item();
            }
        }
    }

    fn start_add_item(&mut self) {
        let field = self.current_field();
        if field.is_scalar() {
            self.start_edit();
            return;
        }
        self.focus_items = true;
        self.input = Some(ConfigInputMode::AddListItem {
            buffer: String::new(),
        });
        self.notice = format!(
            "Adding item to '{}' — Enter to add, Esc to cancel.",
            field.key()
        );
    }

    fn delete_selected_item(&mut self) {
        let field = self.current_field();
        if let Some(list) = field.get_list_mut(&mut self.draft) {
            if self.item_idx < list.len() {
                let removed = list.remove(self.item_idx);
                self.dirty = true;
                self.clamp_item_idx();
                self.notice = format!(
                    "Removed '{removed}' from '{}' (press 's' to save).",
                    field.key()
                );
            } else {
                self.notice = format!("'{}' is already empty.", field.key());
            }
        } else {
            self.notice = "Scalar fields cannot be deleted; press Enter/e to edit.".into();
        }
    }

    fn commit_input(&mut self) {
        let Some(input) = self.input.take() else {
            return;
        };
        let field = self.current_field();
        match input {
            ConfigInputMode::EditScalar { buffer } => {
                let trimmed = buffer.trim().to_string();
                if trimmed.is_empty() {
                    self.notice = format!("'{}' cannot be empty.", field.key());
                    return;
                }
                if field.set_scalar(&mut self.draft, trimmed.clone()) {
                    self.dirty = true;
                    self.notice =
                        format!("Set '{}' = '{trimmed}' (press 's' to save).", field.key());
                }
            }
            ConfigInputMode::AddListItem { buffer } => {
                let trimmed = buffer.trim().to_string();
                if trimmed.is_empty() {
                    self.notice = "Item cannot be empty.".into();
                    return;
                }
                if let Some(list) = field.get_list_mut(&mut self.draft) {
                    if list.iter().any(|v| v == &trimmed) {
                        self.notice = format!("'{trimmed}' is already in '{}'.", field.key());
                        return;
                    }
                    list.push(trimmed.clone());
                    self.item_idx = list.len().saturating_sub(1);
                    self.dirty = true;
                    self.notice = format!(
                        "Added '{trimmed}' to '{}' (press 's' to save).",
                        field.key()
                    );
                }
            }
            ConfigInputMode::EditListItem { index, buffer } => {
                let trimmed = buffer.trim().to_string();
                if trimmed.is_empty() {
                    self.notice = "Item cannot be empty (use 'd' to delete).".into();
                    return;
                }
                if let Some(list) = field.get_list_mut(&mut self.draft) {
                    if let Some(slot) = list.get_mut(index) {
                        *slot = trimmed.clone();
                        self.dirty = true;
                        self.notice = format!(
                            "Updated {}[{index}] = '{trimmed}' (press 's' to save).",
                            field.key()
                        );
                    }
                }
            }
        }
    }

    fn save_to_context(&mut self, ctx: &mut SuiteContext) -> Result<()> {
        if ctx.dry_run {
            ctx.config = self.draft.clone();
            self.dirty = false;
            ctx.logger.info(format!(
                "[DRY-RUN] Would save updated config to {} (applied to in-memory preview).",
                ctx.paths.config_file.display()
            ));
            self.notice = "DRY-RUN: Applied to live preview (not written to disk).".into();
            return Ok(());
        }
        self.draft.save_atomic(&ctx.paths.config_file)?;
        ctx.config = self.draft.clone();
        self.dirty = false;
        ctx.logger.ok(format!(
            "Saved configuration to {} via Interactive Config Editor.",
            ctx.paths.config_file.display()
        ));
        self.notice = format!("Saved atomically to {}.", ctx.paths.config_file.display());
        Ok(())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum HiveEntryKind {
    Present,
    Orphaned,
    Untracked,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct HiveManagerEntry {
    name: String,
    kind: HiveEntryKind,
}

#[derive(Debug, Clone)]
struct HiveManagerState {
    entries: Vec<HiveManagerEntry>,
    selected: usize,
    notice: String,
}

impl HiveManagerState {
    fn from_inventory(inv: &HiveInventory) -> Self {
        let mut entries = Vec::new();
        for name in &inv.registered_present {
            entries.push(HiveManagerEntry {
                name: name.clone(),
                kind: HiveEntryKind::Present,
            });
        }
        for name in &inv.registered_orphaned {
            entries.push(HiveManagerEntry {
                name: name.clone(),
                kind: HiveEntryKind::Orphaned,
            });
        }
        for name in &inv.untracked_live {
            entries.push(HiveManagerEntry {
                name: name.clone(),
                kind: HiveEntryKind::Untracked,
            });
        }
        Self {
            entries,
            selected: 0,
            notice: "a: Adopt untracked | p: Prune orphaned | e: Eject present | r: Refresh | Esc: Close"
                .into(),
        }
    }

    fn refresh(&mut self, inv: &HiveInventory) {
        let prev = self.selected;
        let updated = Self::from_inventory(inv);
        self.entries = updated.entries;
        if self.entries.is_empty() {
            self.selected = 0;
        } else {
            self.selected = prev.min(self.entries.len() - 1);
        }
    }

    fn current(&self) -> Option<&HiveManagerEntry> {
        self.entries.get(self.selected)
    }
}

/// Pure stdlib Base64 encoder (RFC 4648) used by the OSC 52 clipboard fallback.
pub fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0];
        let b1 = if chunk.len() > 1 { chunk[1] } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] } else { 0 };
        let triple = ((b0 as u32) << 16) | ((b1 as u32) << 8) | (b2 as u32);
        out.push(TABLE[((triple >> 18) & 0x3F) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3F) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3F) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3F) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

fn try_clipboard_cmd(program: &str, args: &[&str], text: &str) -> bool {
    let Ok(mut child) = Command::new(program)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
    else {
        return false;
    };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(text.as_bytes());
    }
    child.wait().is_ok_and(|s| s.success())
}

/// Copy text to the host clipboard (`wl-copy` -> `xclip` -> `xsel` -> OSC 52 terminal escape).
fn copy_text_to_clipboard(text: &str) -> &'static str {
    if try_clipboard_cmd("wl-copy", &[], text) {
        return "wl-copy";
    }
    if try_clipboard_cmd("xclip", &["-selection", "clipboard"], text) {
        return "xclip";
    }
    if try_clipboard_cmd("xsel", &["--clipboard", "--input"], text) {
        return "xsel";
    }
    let encoded = base64_encode(text.as_bytes());
    let mut stdout = io::stdout();
    let _ = write!(stdout, "\x1b]52;c;{encoded}\x07");
    let _ = stdout.flush();
    "OSC-52"
}

#[derive(Debug)]
struct WorkerCompletion {
    label: String,
    elapsed: Duration,
    result: Result<()>,
    updated_config: SuiteConfig,
}

#[derive(Debug)]
enum UiMode {
    Normal,
    Search,
    FullscreenOutput,
    ConfigEditor(Box<ConfigEditorState>),
    HiveManager(Box<HiveManagerState>),
    Running {
        label: String,
        started_at: Instant,
        spinner_tick: usize,
        cancel_requested: bool,
        fullscreen_output: bool,
    },
    ConfirmDestructive {
        tasks: Vec<(String, String)>,
    },
    InputArg {
        task_id: String,
        task_name: String,
        prompt: String,
        buffer: String,
    },
}

struct TuiApp {
    tasks: Vec<TaskDescriptor>,
    focus: FocusPane,
    category_idx: usize,
    selected: usize,
    selected_batch: Vec<String>,
    filter: String,
    mode: UiMode,
    status_line: String,
    /// Wrapped rows scrolled upward from the bottom of the Output viewport (`0` = auto-follow tail).
    log_scroll_offset: usize,
    hive_inventory: HiveInventory,
    mouse_capture_enabled: bool,
    layout: UiLayoutRects,
    worker_rx: Option<Receiver<WorkerCompletion>>,
}

impl TuiApp {
    fn new(ctx: &SuiteContext) -> Self {
        Self {
            tasks: canonical_tasks(),
            focus: FocusPane::Tasks,
            category_idx: 0,
            selected: 0,
            selected_batch: Vec::new(),
            filter: String::new(),
            mode: UiMode::Normal,
            status_line: "Ready — Tab: pane | Space: multi-select | y: copy log | m: mouse select/scroll | H: hive | c: config".into(),
            log_scroll_offset: 0,
            hive_inventory: scan_hive_inventory(ctx),
            mouse_capture_enabled: true,
            layout: UiLayoutRects::default(),
            worker_rx: None,
        }
    }

    fn refresh_hive_inventory(&mut self, ctx: &SuiteContext) {
        self.hive_inventory = scan_hive_inventory(ctx);
    }

    fn current_category(&self) -> TaskCategory {
        let cats = TaskCategory::all();
        cats.get(self.category_idx)
            .copied()
            .unwrap_or(TaskCategory::Services)
    }

    fn category_task_count(&self, category: TaskCategory) -> usize {
        self.tasks.iter().filter(|t| t.category == category).count()
    }

    fn filtered_tasks(&self) -> Vec<&TaskDescriptor> {
        let cat = self.current_category();
        let needle = self.filter.trim().to_ascii_lowercase();
        self.tasks
            .iter()
            .filter(|t| {
                let cat_match = if needle.is_empty() {
                    t.category == cat
                } else {
                    true
                };
                let text_match = needle.is_empty()
                    || t.name.to_ascii_lowercase().contains(&needle)
                    || t.id.to_ascii_lowercase().contains(&needle)
                    || t.summary.to_ascii_lowercase().contains(&needle);
                cat_match && text_match
            })
            .collect()
    }

    fn clamp_selection(&mut self) {
        let len = self.filtered_tasks().len();
        if len == 0 {
            self.selected = 0;
        } else if self.selected >= len {
            self.selected = len - 1;
        }
    }

    fn toggle_batch_selection(&mut self, task: &TaskDescriptor) -> bool {
        if task.requires_arg.is_some() || task.id == "config.edit" || task.id == "pac.ui" {
            self.status_line = format!(
                "'{}' requires interactive input; press Enter directly to run it.",
                task.name
            );
            return false;
        }
        if let Some(pos) = self.selected_batch.iter().position(|id| id == task.id) {
            self.selected_batch.remove(pos);
            self.status_line = format!(
                "Unchecked '{}' ({} selected).",
                task.name,
                self.selected_batch.len()
            );
        } else {
            self.selected_batch.push(task.id.to_string());
            self.status_line = format!(
                "Selected '{}' ({} queued — press Enter to run batch, x to clear).",
                task.name,
                self.selected_batch.len()
            );
        }
        true
    }

    fn clear_batch_selection(&mut self) {
        self.selected_batch.clear();
        self.status_line = "Cleared batch task selection.".into();
    }

    fn is_batch_selected(&self, task_id: &str) -> bool {
        self.selected_batch.iter().any(|id| id == task_id)
    }

    fn max_log_scroll(&self, raw_lines: &[String], width: usize, height: usize) -> usize {
        let wrapped = wrap_log_lines(raw_lines, width);
        wrapped.len().saturating_sub(height.max(1))
    }

    fn scroll_log_up(&mut self, step: usize, max_offset: usize) {
        self.log_scroll_offset = self.log_scroll_offset.saturating_add(step).min(max_offset);
    }

    fn scroll_log_down(&mut self, step: usize) {
        self.log_scroll_offset = self.log_scroll_offset.saturating_sub(step);
    }

    fn scroll_log_top(&mut self, max_offset: usize) {
        self.log_scroll_offset = max_offset;
    }

    fn scroll_log_bottom(&mut self) {
        self.log_scroll_offset = 0;
    }
}

/// Wrap raw log lines to `max_width` display columns (UTF-8 char-safe, never panics).
pub fn wrap_log_lines(lines: &[String], max_width: usize) -> Vec<String> {
    let width = max_width.max(1);
    let mut wrapped = Vec::with_capacity(lines.len());
    for raw in lines {
        for sub in raw.split('\n') {
            if sub.is_empty() {
                wrapped.push(String::new());
                continue;
            }
            let mut current = String::new();
            let mut count = 0usize;
            for ch in sub.chars() {
                if count >= width {
                    wrapped.push(std::mem::take(&mut current));
                    count = 0;
                }
                current.push(ch);
                count += 1;
            }
            if !current.is_empty() {
                wrapped.push(current);
            }
        }
    }
    wrapped
}

/// Launch the `linutil`-inspired Ratatui TUI with left category sidebar, multi-select task
/// queue, live Hive inventory panel, native in-TUI Config Editor, mouse & keyboard scrollable
/// output viewport with scrollbar, and fullscreen log viewer.
pub fn run_tui(ctx: &mut SuiteContext) -> Result<()> {
    enable_raw_mode().map_err(|e| ServiceError::io("enable_raw_mode", e))?;
    let mut stdout = io::stdout();
    execute!(stdout, EnterAlternateScreen, EnableMouseCapture)
        .map_err(|e| ServiceError::io("EnterAlternateScreen", e))?;

    let backend = CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend).map_err(|e| ServiceError::io("Terminal::new", e))?;

    let mut app = TuiApp::new(ctx);
    let run_result = event_loop(&mut terminal, &mut app, ctx);

    ctx.request_cancel();
    let _ = disable_raw_mode();
    let _ = execute!(
        terminal.backend_mut(),
        DisableMouseCapture,
        LeaveAlternateScreen
    );
    let _ = terminal.show_cursor();

    run_result
}

fn event_loop(
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
) -> Result<()> {
    loop {
        poll_worker(app, ctx);

        if let UiMode::Running {
            spinner_tick,
            started_at,
            label,
            cancel_requested,
            ..
        } = &mut app.mode
        {
            *spinner_tick = spinner_tick.wrapping_add(1);
            let frame_glyph = SPINNER_FRAMES[*spinner_tick % SPINNER_FRAMES.len()];
            let elapsed = format_elapsed(started_at.elapsed());
            if *cancel_requested {
                app.status_line = format!(
                    "{frame_glyph} CANCELLING '{label}' ({elapsed}) — waiting for shutdown..."
                );
            } else {
                app.status_line = format!(
                    "{frame_glyph} RUNNING '{label}' ({elapsed}) | c/Esc: cancel | o: full log | ↑↓/PgUp/PgDn/wheel: scroll"
                );
            }
        }

        app.clamp_selection();
        terminal
            .draw(|frame| draw_ui(frame, app, ctx))
            .map_err(|e| ServiceError::io("terminal.draw", e))?;

        let poll_timeout = if matches!(app.mode, UiMode::Running { .. }) {
            Duration::from_millis(80)
        } else {
            Duration::from_millis(120)
        };

        if !event::poll(poll_timeout).map_err(|e| ServiceError::io("event::poll", e))? {
            continue;
        }

        let ev = event::read().map_err(|e| ServiceError::io("event::read", e))?;
        let raw_lines = ctx.logger.recent_lines();
        let max_scroll = app.max_log_scroll(
            &raw_lines,
            app.layout.output_inner_width,
            app.layout.output_inner_height,
        );

        match ev {
            Event::Mouse(mouse) => {
                handle_mouse_event(mouse, app, max_scroll);
                continue;
            }
            Event::Key(key)
                if key.kind == KeyEventKind::Press
                    && handle_key_event(
                        key.code,
                        key.modifiers,
                        terminal,
                        app,
                        ctx,
                        max_scroll,
                    )? =>
            {
                break;
            }
            _ => {}
        }
    }
    Ok(())
}

fn toggle_mouse_capture(terminal: &mut Terminal<CrosstermBackend<io::Stdout>>, app: &mut TuiApp) {
    app.mouse_capture_enabled = !app.mouse_capture_enabled;
    if app.mouse_capture_enabled {
        let _ = execute!(terminal.backend_mut(), EnableMouseCapture);
        app.status_line =
            "Mouse mode: SCROLL (wheel scrolls panes; press 'm' for text select/copy).".into();
    } else {
        let _ = execute!(terminal.backend_mut(), DisableMouseCapture);
        app.status_line = "Mouse mode: SELECT (click-and-drag highlights text natively; press 'm' for wheel scroll).".into();
    }
}

fn yank_output_to_clipboard(app: &mut TuiApp, ctx: &SuiteContext) {
    let lines = ctx.logger.recent_lines();
    if lines.is_empty() {
        app.status_line = "Output buffer is empty — nothing to copy.".into();
        return;
    }
    let payload = lines.join("\n");
    let backend = copy_text_to_clipboard(&payload);
    app.status_line = format!(
        "OK: Copied {} log line(s) to clipboard via {backend}.",
        lines.len()
    );
}

fn handle_mouse_event(mouse: MouseEvent, app: &mut TuiApp, max_scroll: usize) {
    let col = mouse.column;
    let row = mouse.row;

    match &app.mode {
        UiMode::FullscreenOutput | UiMode::Running { .. } => match mouse.kind {
            MouseEventKind::ScrollUp => app.scroll_log_up(3, max_scroll),
            MouseEventKind::ScrollDown => app.scroll_log_down(3),
            _ => {}
        },
        UiMode::Normal => match mouse.kind {
            MouseEventKind::ScrollUp => {
                if rect_contains(app.layout.output, col, row) || app.focus == FocusPane::Output {
                    app.scroll_log_up(3, max_scroll);
                } else if rect_contains(app.layout.categories, col, row) {
                    let count = TaskCategory::all().len();
                    if count > 0 {
                        app.category_idx = (app.category_idx + count - 1) % count;
                        app.selected = 0;
                    }
                } else if rect_contains(app.layout.tasks, col, row) {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + len - 1) % len;
                    }
                } else {
                    app.scroll_log_up(3, max_scroll);
                }
            }
            MouseEventKind::ScrollDown => {
                if rect_contains(app.layout.output, col, row) || app.focus == FocusPane::Output {
                    app.scroll_log_down(3);
                } else if rect_contains(app.layout.categories, col, row) {
                    let count = TaskCategory::all().len();
                    if count > 0 {
                        app.category_idx = (app.category_idx + 1) % count;
                        app.selected = 0;
                    }
                } else if rect_contains(app.layout.tasks, col, row) {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + 1) % len;
                    }
                } else {
                    app.scroll_log_down(3);
                }
            }
            MouseEventKind::Down(MouseButton::Left) => {
                if rect_contains(app.layout.categories, col, row) {
                    app.focus = FocusPane::Categories;
                    let idx =
                        row.saturating_sub(app.layout.categories.y.saturating_add(1)) as usize;
                    if idx < TaskCategory::all().len() {
                        app.category_idx = idx;
                        app.selected = 0;
                    }
                } else if rect_contains(app.layout.tasks, col, row) {
                    app.focus = FocusPane::Tasks;
                    let idx = row.saturating_sub(app.layout.tasks.y.saturating_add(1)) as usize;
                    if idx < app.filtered_tasks().len() {
                        app.selected = idx;
                    }
                } else if rect_contains(app.layout.output, col, row) {
                    app.focus = FocusPane::Output;
                }
            }
            _ => {}
        },
        _ => {}
    }
}

fn handle_key_event(
    code: KeyCode,
    modifiers: KeyModifiers,
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
    max_scroll: usize,
) -> Result<bool> {
    let page_step = app.layout.output_inner_height.saturating_sub(2).max(5);

    match &mut app.mode {
        UiMode::Running {
            cancel_requested,
            fullscreen_output,
            ..
        } => match code {
            KeyCode::Char('c') | KeyCode::Esc => {
                if !*cancel_requested {
                    *cancel_requested = true;
                    ctx.request_cancel();
                    ctx.logger
                        .warn("Cancellation requested by operator (SIGTERM -> 3s -> SIGKILL)...");
                }
            }
            KeyCode::Char('o') | KeyCode::Char('f') => {
                *fullscreen_output = !*fullscreen_output;
            }
            KeyCode::Char('y') => yank_output_to_clipboard(app, ctx),
            KeyCode::Char('m') => toggle_mouse_capture(terminal, app),
            KeyCode::Up | KeyCode::Char('k') => app.scroll_log_up(1, max_scroll),
            KeyCode::Down | KeyCode::Char('j') => app.scroll_log_down(1),
            KeyCode::PageUp | KeyCode::Char('[') => app.scroll_log_up(page_step, max_scroll),
            KeyCode::PageDown | KeyCode::Char(']') => app.scroll_log_down(page_step),
            KeyCode::Home | KeyCode::Char('g') => app.scroll_log_top(max_scroll),
            KeyCode::End | KeyCode::Char('G') => app.scroll_log_bottom(),
            _ => {}
        },
        UiMode::FullscreenOutput => match code {
            KeyCode::Esc | KeyCode::Char('o') | KeyCode::Char('f') | KeyCode::Char('q') => {
                app.mode = UiMode::Normal;
            }
            KeyCode::Char('y') => yank_output_to_clipboard(app, ctx),
            KeyCode::Char('m') => toggle_mouse_capture(terminal, app),
            KeyCode::Up | KeyCode::Char('k') => app.scroll_log_up(1, max_scroll),
            KeyCode::Down | KeyCode::Char('j') => app.scroll_log_down(1),
            KeyCode::PageUp | KeyCode::Char('[') => app.scroll_log_up(page_step, max_scroll),
            KeyCode::PageDown | KeyCode::Char(']') => app.scroll_log_down(page_step),
            KeyCode::Home | KeyCode::Char('g') => app.scroll_log_top(max_scroll),
            KeyCode::End | KeyCode::Char('G') => app.scroll_log_bottom(),
            _ => {}
        },
        UiMode::ConfigEditor(editor) => {
            if let Some(input) = &mut editor.input {
                match code {
                    KeyCode::Esc => {
                        editor.input = None;
                        editor.notice = "Edit cancelled.".into();
                    }
                    KeyCode::Enter => {
                        editor.commit_input();
                    }
                    KeyCode::Backspace => match input {
                        ConfigInputMode::EditScalar { buffer }
                        | ConfigInputMode::AddListItem { buffer }
                        | ConfigInputMode::EditListItem { buffer, .. } => {
                            buffer.pop();
                        }
                    },
                    KeyCode::Char(c) => match input {
                        ConfigInputMode::EditScalar { buffer }
                        | ConfigInputMode::AddListItem { buffer }
                        | ConfigInputMode::EditListItem { buffer, .. } => {
                            buffer.push(c);
                        }
                    },
                    _ => {}
                }
                return Ok(false);
            }

            match code {
                KeyCode::Esc | KeyCode::Char('q') => {
                    let was_dirty = editor.dirty;
                    app.mode = UiMode::Normal;
                    app.status_line = if was_dirty {
                        "Closed Config Editor (unsaved edits discarded).".into()
                    } else {
                        "Closed Config Editor.".into()
                    };
                }
                KeyCode::Tab | KeyCode::BackTab => {
                    editor.focus_items = !editor.focus_items;
                    editor.clamp_item_idx();
                }
                KeyCode::Right | KeyCode::Char('l') => {
                    editor.focus_items = true;
                    editor.clamp_item_idx();
                }
                KeyCode::Left | KeyCode::Char('h') => {
                    editor.focus_items = false;
                }
                KeyCode::Down | KeyCode::Char('j') => {
                    if editor.focus_items {
                        let len = editor
                            .current_field()
                            .get_list(&editor.draft)
                            .map_or(0, <[String]>::len);
                        if len > 0 {
                            editor.item_idx = (editor.item_idx + 1) % len;
                        }
                    } else {
                        let len = ConfigFieldId::ALL.len();
                        editor.field_idx = (editor.field_idx + 1) % len;
                        editor.item_idx = 0;
                    }
                }
                KeyCode::Up | KeyCode::Char('k') => {
                    if editor.focus_items {
                        let len = editor
                            .current_field()
                            .get_list(&editor.draft)
                            .map_or(0, <[String]>::len);
                        if len > 0 {
                            editor.item_idx = (editor.item_idx + len - 1) % len;
                        }
                    } else {
                        let len = ConfigFieldId::ALL.len();
                        editor.field_idx = (editor.field_idx + len - 1) % len;
                        editor.item_idx = 0;
                    }
                }
                KeyCode::Enter | KeyCode::Char('e') => {
                    if !editor.focus_items && !editor.current_field().is_scalar() {
                        editor.focus_items = true;
                        editor.clamp_item_idx();
                        editor.notice =
                            "Focused list items — Enter/e: edit | a: add | d: delete | ←: fields"
                                .into();
                    } else {
                        editor.start_edit();
                    }
                }
                KeyCode::Char('a') => editor.start_add_item(),
                KeyCode::Char('d') | KeyCode::Delete => editor.delete_selected_item(),
                KeyCode::Char('s') => {
                    if let Err(err) = editor.save_to_context(ctx) {
                        editor.notice = format!("Save FAILED: {err}");
                        ctx.logger.fail(format!("Config save failed: {err}"));
                    } else {
                        app.refresh_hive_inventory(ctx);
                    }
                }
                KeyCode::Char('r') => {
                    editor.draft = ctx.config.clone();
                    editor.dirty = false;
                    editor.clamp_item_idx();
                    editor.notice = "Reverted unsaved changes to active config.".into();
                }
                KeyCode::Char('E') => {
                    app.mode = UiMode::Normal;
                    open_external_editor_from_tui(terminal, app, ctx)?;
                }
                _ => {}
            }
        }
        UiMode::HiveManager(mgr) => match code {
            KeyCode::Esc | KeyCode::Char('q') => {
                app.mode = UiMode::Normal;
                app.status_line = "Closed Interactive Hive Manager.".into();
            }
            KeyCode::Down | KeyCode::Char('j') => {
                if !mgr.entries.is_empty() {
                    mgr.selected = (mgr.selected + 1) % mgr.entries.len();
                }
            }
            KeyCode::Up | KeyCode::Char('k') => {
                if !mgr.entries.is_empty() {
                    mgr.selected = (mgr.selected + mgr.entries.len() - 1) % mgr.entries.len();
                }
            }
            KeyCode::Char('r') => {
                app.hive_inventory = scan_hive_inventory(ctx);
                mgr.refresh(&app.hive_inventory);
                mgr.notice = "Refreshed live Hive inventory.".into();
            }
            KeyCode::Char('a') => {
                if let Some(entry) = mgr.current().cloned() {
                    if entry.kind == HiveEntryKind::Untracked {
                        match adopt_hive_tool(ctx, &entry.name) {
                            Ok(()) => {
                                app.hive_inventory = scan_hive_inventory(ctx);
                                mgr.refresh(&app.hive_inventory);
                                mgr.notice =
                                    format!("OK: Adopted '{}' into config.json.", entry.name);
                            }
                            Err(e) => {
                                mgr.notice = format!("ERR: Adopt failed: {e}");
                            }
                        }
                    } else {
                        mgr.notice =
                            format!("'{}' is not untracked — nothing to adopt.", entry.name);
                    }
                }
            }
            KeyCode::Char('p') => {
                if let Some(entry) = mgr.current().cloned() {
                    if entry.kind == HiveEntryKind::Orphaned {
                        match prune_orphaned_hive_tool(ctx, &entry.name) {
                            Ok(()) => {
                                app.hive_inventory = scan_hive_inventory(ctx);
                                mgr.refresh(&app.hive_inventory);
                                mgr.notice = format!(
                                    "OK: Pruned orphaned '{}' from config.json.",
                                    entry.name
                                );
                            }
                            Err(e) => {
                                mgr.notice = format!("ERR: Prune failed: {e}");
                            }
                        }
                    } else {
                        mgr.notice = format!(
                            "'{}' is not orphaned — use 'e' to eject present tools.",
                            entry.name
                        );
                    }
                }
            }
            KeyCode::Char('e') => {
                if let Some(entry) = mgr.current().cloned() {
                    if entry.kind == HiveEntryKind::Present {
                        let name = entry.name;
                        app.mode = UiMode::Normal;
                        spawn_batch_worker(
                            app,
                            ctx,
                            vec![(
                                "hive.eject".to_string(),
                                format!("Eject Hive Tool ({name})"),
                            )],
                            Some(name),
                            true,
                        );
                    } else {
                        mgr.notice = format!(
                            "'{}' is not present — use 'p' for orphaned or 'a' for untracked.",
                            entry.name
                        );
                    }
                }
            }
            _ => {}
        },
        UiMode::Normal => match code {
            KeyCode::Char('q') => return Ok(true),
            KeyCode::Char('c') if modifiers.contains(KeyModifiers::CONTROL) => return Ok(true),
            KeyCode::Esc => {
                if !app.filter.is_empty() {
                    app.filter.clear();
                    app.selected = 0;
                    app.status_line = "Cleared search filter.".into();
                } else if app.focus == FocusPane::Output {
                    app.focus = FocusPane::Tasks;
                } else {
                    return Ok(true);
                }
            }
            KeyCode::Tab => {
                app.focus = app.focus.next();
            }
            KeyCode::BackTab => {
                app.focus = app.focus.prev();
            }
            KeyCode::Left | KeyCode::Char('h') => {
                app.focus = FocusPane::Categories;
            }
            KeyCode::Right | KeyCode::Char('l') => {
                if app.focus == FocusPane::Categories {
                    app.focus = FocusPane::Tasks;
                } else {
                    app.focus = FocusPane::Output;
                }
            }
            KeyCode::Down | KeyCode::Char('j') => match app.focus {
                FocusPane::Categories => {
                    let count = TaskCategory::all().len();
                    app.category_idx = (app.category_idx + 1) % count;
                    app.selected = 0;
                }
                FocusPane::Tasks => {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + 1) % len;
                    }
                }
                FocusPane::Output => app.scroll_log_down(1),
            },
            KeyCode::Up | KeyCode::Char('k') => match app.focus {
                FocusPane::Categories => {
                    let count = TaskCategory::all().len();
                    app.category_idx = (app.category_idx + count - 1) % count;
                    app.selected = 0;
                }
                FocusPane::Tasks => {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + len - 1) % len;
                    }
                }
                FocusPane::Output => app.scroll_log_up(1, max_scroll),
            },
            KeyCode::PageUp | KeyCode::Char('[') => app.scroll_log_up(page_step, max_scroll),
            KeyCode::PageDown | KeyCode::Char(']') => app.scroll_log_down(page_step),
            KeyCode::Home | KeyCode::Char('g') if app.focus == FocusPane::Output => {
                app.scroll_log_top(max_scroll);
            }
            KeyCode::End | KeyCode::Char('G') => app.scroll_log_bottom(),
            KeyCode::Char('o') | KeyCode::Char('f') => {
                app.mode = UiMode::FullscreenOutput;
            }
            KeyCode::Char('c') => {
                app.mode =
                    UiMode::ConfigEditor(Box::new(ConfigEditorState::new(ctx.config.clone())));
            }
            KeyCode::Char('H') => {
                app.refresh_hive_inventory(ctx);
                app.mode = UiMode::HiveManager(Box::new(HiveManagerState::from_inventory(
                    &app.hive_inventory,
                )));
            }
            KeyCode::Char('y') => yank_output_to_clipboard(app, ctx),
            KeyCode::Char('m') => toggle_mouse_capture(terminal, app),
            KeyCode::Char('/') => {
                app.mode = UiMode::Search;
                app.focus = FocusPane::Tasks;
                app.status_line = "Filter tasks (Enter to keep, Esc to clear)".into();
            }
            KeyCode::Char('d') => {
                ctx.dry_run = !ctx.dry_run;
                app.status_line = format!(
                    "Execution mode toggled to {}.",
                    if ctx.dry_run { "DRY-RUN" } else { "LIVE" }
                );
            }
            KeyCode::Char(' ') => {
                if app.focus == FocusPane::Tasks {
                    if let Some(task) = app.filtered_tasks().get(app.selected).copied().cloned() {
                        app.toggle_batch_selection(&task);
                    }
                }
            }
            KeyCode::Char('x') => {
                if !app.selected_batch.is_empty() {
                    app.clear_batch_selection();
                }
            }
            KeyCode::Enter => {
                if app.focus == FocusPane::Categories {
                    app.focus = FocusPane::Tasks;
                } else if app.focus == FocusPane::Output {
                    app.mode = UiMode::FullscreenOutput;
                } else {
                    trigger_selected_execution(terminal, app, ctx)?;
                }
            }
            _ => {}
        },
        UiMode::Search => match code {
            KeyCode::Esc => {
                app.filter.clear();
                app.selected = 0;
                app.mode = UiMode::Normal;
                app.status_line = "Filter cleared.".into();
            }
            KeyCode::Enter => {
                app.mode = UiMode::Normal;
                app.status_line = format!("Active filter: '{}'", app.filter);
            }
            KeyCode::Backspace => {
                app.filter.pop();
                app.selected = 0;
            }
            KeyCode::Char(c) => {
                app.filter.push(c);
                app.selected = 0;
            }
            _ => {}
        },
        UiMode::ConfirmDestructive { tasks } => {
            let pending = tasks.clone();
            match code {
                KeyCode::Char('y') | KeyCode::Char('Y') => {
                    app.mode = UiMode::Normal;
                    app.selected_batch.clear();
                    spawn_batch_worker(app, ctx, pending, None, true);
                }
                KeyCode::Char('n') | KeyCode::Char('N') | KeyCode::Esc => {
                    app.mode = UiMode::Normal;
                    app.status_line = "Cancelled destructive task.".into();
                }
                _ => {}
            }
        }
        UiMode::InputArg {
            task_id,
            task_name,
            buffer,
            ..
        } => match code {
            KeyCode::Esc => {
                app.mode = UiMode::Normal;
                app.status_line = "Cancelled input.".into();
            }
            KeyCode::Backspace => {
                buffer.pop();
            }
            KeyCode::Char(c) => {
                buffer.push(c);
            }
            KeyCode::Enter => {
                let id = task_id.clone();
                let name = task_name.clone();
                let arg = buffer.trim().to_string();
                app.mode = UiMode::Normal;
                if arg.is_empty() {
                    app.status_line = "Argument cannot be empty.".into();
                } else {
                    spawn_batch_worker(app, ctx, vec![(id, name)], Some(arg), true);
                }
            }
            _ => {}
        },
    }

    Ok(false)
}

fn trigger_selected_execution(
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
) -> Result<()> {
    if !app.selected_batch.is_empty() {
        let mut queued = Vec::new();
        let mut any_destructive = false;
        for id in &app.selected_batch {
            if let Some(desc) = app.tasks.iter().find(|t| t.id == id) {
                if desc.safety == TaskSafety::Destructive {
                    any_destructive = true;
                }
                queued.push((desc.id.to_string(), desc.name.to_string()));
            }
        }
        if queued.is_empty() {
            app.selected_batch.clear();
            return Ok(());
        }
        if any_destructive && !ctx.dry_run {
            app.mode = UiMode::ConfirmDestructive { tasks: queued };
        } else {
            app.selected_batch.clear();
            spawn_batch_worker(app, ctx, queued, None, false);
        }
        return Ok(());
    }

    let Some(task) = app.filtered_tasks().get(app.selected).copied().cloned() else {
        return Ok(());
    };

    if task.id == "config.edit" {
        app.mode = UiMode::ConfigEditor(Box::new(ConfigEditorState::new(ctx.config.clone())));
        return Ok(());
    }

    if task.id == "pac.ui" && !ctx.dry_run {
        run_interactive_handoff(terminal, app, ctx, "pac.ui", "4ndr0pac Interactive UI")?;
        return Ok(());
    }

    if let Some(arg_prompt) = task.requires_arg {
        app.mode = UiMode::InputArg {
            task_id: task.id.to_string(),
            task_name: task.name.to_string(),
            prompt: arg_prompt.to_string(),
            buffer: String::new(),
        };
    } else if task.safety == TaskSafety::Destructive && !ctx.dry_run {
        app.mode = UiMode::ConfirmDestructive {
            tasks: vec![(task.id.to_string(), task.name.to_string())],
        };
    } else {
        spawn_batch_worker(
            app,
            ctx,
            vec![(task.id.to_string(), task.name.to_string())],
            None,
            false,
        );
    }
    Ok(())
}

fn open_external_editor_from_tui(
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
) -> Result<()> {
    run_interactive_handoff(terminal, app, ctx, "config.edit", "External $EDITOR")
}

fn run_interactive_handoff(
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
    task_id: &str,
    label: &str,
) -> Result<()> {
    let _ = disable_raw_mode();
    let _ = execute!(
        terminal.backend_mut(),
        DisableMouseCapture,
        LeaveAlternateScreen
    );
    let _ = terminal.show_cursor();

    let res = execute_task_by_id(ctx, task_id, None, false);

    let _ = enable_raw_mode();
    let _ = execute!(terminal.backend_mut(), EnterAlternateScreen);
    if app.mouse_capture_enabled {
        let _ = execute!(terminal.backend_mut(), EnableMouseCapture);
    }
    let _ = terminal.clear();

    app.refresh_hive_inventory(ctx);
    match res {
        Ok(()) => {
            app.status_line = format!("OK: Returned from {label}.");
        }
        Err(e) => {
            ctx.logger.fail(format!("{label} error: {e}"));
            app.status_line = format!("ERR: {label} failed: {e}");
        }
    }
    Ok(())
}

/// Spawn one or more tasks sequentially on a background worker thread so the Ratatui UI stays
/// responsive, streams live logs, animates a spinner, and supports live cancellation.
fn spawn_batch_worker(
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
    tasks: Vec<(String, String)>,
    arg: Option<String>,
    force: bool,
) {
    if tasks.is_empty() {
        return;
    }

    ctx.reset_cancel();
    app.log_scroll_offset = 0;

    let label = if tasks.len() == 1 {
        tasks[0].1.clone()
    } else {
        format!("Batch ({} tasks)", tasks.len())
    };

    let (tx, rx) = mpsc::channel();
    let mut worker_ctx = ctx.clone();
    let worker_label = label.clone();

    thread::spawn(move || {
        let started = Instant::now();
        let total = tasks.len();
        let mut final_res: Result<()> = Ok(());

        for (idx, (task_id, task_name)) in tasks.iter().enumerate() {
            if worker_ctx.is_cancelled() {
                final_res = Err(ServiceError::Cancelled(format!(
                    "batch cancelled before '{task_id}'"
                )));
                break;
            }
            if total > 1 {
                worker_ctx.logger.info(format!(
                    "=== [{}/{}] Starting '{task_name}' ({task_id}) [dry_run={}] ===",
                    idx + 1,
                    total,
                    worker_ctx.dry_run
                ));
            } else {
                worker_ctx.logger.info(format!(
                    "=== Starting '{task_name}' ({task_id}) [dry_run={}] ===",
                    worker_ctx.dry_run
                ));
            }

            let step_res = execute_task_by_id(&mut worker_ctx, task_id, arg.as_deref(), force);
            match step_res {
                Ok(()) => {
                    worker_ctx
                        .logger
                        .ok(format!("Task '{task_name}' ({task_id}) completed."));
                }
                Err(ServiceError::Cancelled(detail)) => {
                    worker_ctx.logger.warn(format!(
                        "Task '{task_name}' ({task_id}) cancelled: {detail}"
                    ));
                    final_res = Err(ServiceError::Cancelled(detail));
                    break;
                }
                Err(err) => {
                    worker_ctx
                        .logger
                        .fail(format!("Task '{task_name}' ({task_id}) failed: {err}"));
                    final_res = Err(err);
                    break;
                }
            }
        }

        let elapsed = started.elapsed();
        let _ = tx.send(WorkerCompletion {
            label: worker_label,
            elapsed,
            result: final_res,
            updated_config: worker_ctx.config,
        });
    });

    app.worker_rx = Some(rx);
    app.mode = UiMode::Running {
        label,
        started_at: Instant::now(),
        spinner_tick: 0,
        cancel_requested: false,
        fullscreen_output: false,
    };
}

fn poll_worker(app: &mut TuiApp, ctx: &mut SuiteContext) {
    let Some(rx) = &app.worker_rx else {
        return;
    };
    match rx.try_recv() {
        Ok(done) => {
            app.worker_rx = None;
            ctx.config = done.updated_config;
            ctx.reset_cancel();
            app.refresh_hive_inventory(ctx);
            let elapsed = format_elapsed(done.elapsed);
            match done.result {
                Ok(()) => {
                    app.status_line = format!(
                        "OK: '{}' completed in {elapsed} (dry_run={}).",
                        done.label, ctx.dry_run
                    );
                }
                Err(ServiceError::Cancelled(_)) => {
                    app.status_line =
                        format!("CANCELLED: '{}' stopped after {elapsed}.", done.label);
                }
                Err(e) => {
                    app.status_line = format!("ERR: '{}' failed after {elapsed}: {e}", done.label);
                }
            }
            app.mode = UiMode::Normal;
        }
        Err(TryRecvError::Empty) => {}
        Err(TryRecvError::Disconnected) => {
            app.worker_rx = None;
            ctx.reset_cancel();
            app.status_line = "ERR: Worker thread disconnected unexpectedly.".into();
            app.mode = UiMode::Normal;
        }
    }
}

fn format_elapsed(d: Duration) -> String {
    let total_secs = d.as_secs();
    let mins = total_secs / 60;
    let secs = total_secs % 60;
    let tenths = d.subsec_millis() / 100;
    format!("{mins:02}:{secs:02}.{tenths}")
}

fn pane_border_style(active: bool) -> Style {
    if active {
        Style::default()
            .fg(Color::Indexed(CYAN_256))
            .add_modifier(Modifier::BOLD)
    } else {
        Style::default().fg(Color::DarkGray)
    }
}

fn draw_ui(frame: &mut Frame, app: &mut TuiApp, ctx: &SuiteContext) {
    let area = frame.area();
    let vertical = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(1),
            Constraint::Percentage(56),
            Constraint::Min(9),
            Constraint::Length(2),
        ])
        .split(area);

    // 1. Compact linutil-style header bar
    let mode_tag = if ctx.dry_run { "DRY-RUN" } else { "LIVE" };
    let cfg_tag = if ctx.paths.config_file.is_file() {
        "cfg:OK"
    } else {
        "cfg:NEW"
    };
    let mouse_tag = if app.mouse_capture_enabled {
        "MOUSE:SCROLL"
    } else {
        "MOUSE:SELECT"
    };
    let batch_tag = if app.selected_batch.is_empty() {
        String::new()
    } else {
        format!(" | Queued: {}", app.selected_batch.len())
    };
    let filter_tag = if app.filter.is_empty() {
        String::new()
    } else {
        format!(" | Filter: '{}'", app.filter)
    };
    let header_line = Line::from(vec![
        Span::styled(
            " Ψ 4ndr0service-rs ",
            Style::default()
                .fg(Color::Black)
                .bg(Color::Indexed(CYAN_256))
                .add_modifier(Modifier::BOLD),
        ),
        Span::styled(
            format!(" [{mode_tag}] "),
            Style::default()
                .fg(if ctx.dry_run {
                    Color::Indexed(ORANGE_256)
                } else {
                    Color::Green
                })
                .add_modifier(Modifier::BOLD),
        ),
        Span::styled(
            format!(" [{mouse_tag}] "),
            Style::default().fg(if app.mouse_capture_enabled {
                Color::Indexed(CYAN_256)
            } else {
                Color::Indexed(ORANGE_256)
            }),
        ),
        Span::styled(
            format!("{cfg_tag}{batch_tag}{filter_tag}"),
            Style::default().fg(Color::Gray),
        ),
    ]);
    frame.render_widget(Paragraph::new(header_line), vertical[0]);

    // 2. Main 3-column linutil workspace: Left Categories | Center Tasks | Right Details & Live Hive
    let columns = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([
            Constraint::Percentage(24),
            Constraint::Percentage(44),
            Constraint::Percentage(32),
        ])
        .split(vertical[1]);

    app.layout.categories = columns[0];
    app.layout.tasks = columns[1];
    app.layout.details = columns[2];
    app.layout.output = vertical[2];

    // Left Sidebar: Vertical Categories
    let cat_items: Vec<ListItem> = TaskCategory::all()
        .iter()
        .map(|cat| {
            let count = app.category_task_count(*cat);
            ListItem::new(Line::from(vec![
                Span::raw(cat.label()),
                Span::styled(format!(" ({count})"), Style::default().fg(Color::DarkGray)),
            ]))
        })
        .collect();
    let mut cat_state = ListState::default();
    cat_state.select(Some(app.category_idx));
    let cat_list = List::new(cat_items)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(pane_border_style(app.focus == FocusPane::Categories))
                .title(if app.focus == FocusPane::Categories {
                    " Categories [FOCUS] "
                } else {
                    " Categories "
                }),
        )
        .highlight_style(
            Style::default()
                .bg(Color::Indexed(236))
                .fg(Color::Indexed(CYAN_256))
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▸ ");
    frame.render_stateful_widget(cat_list, columns[0], &mut cat_state);

    // Center Pane: Tasks with multi-select checkboxes
    let filtered = app.filtered_tasks();
    let task_items: Vec<ListItem> = filtered
        .iter()
        .map(|t| {
            let checked = if app.is_batch_selected(t.id) {
                "[x] "
            } else if t.requires_arg.is_some() || t.id == "config.edit" || t.id == "pac.ui" {
                " ·  "
            } else {
                "[ ] "
            };
            let (badge, color) = match t.safety {
                TaskSafety::ReadOnly => ("[SAFE]", Color::Indexed(CYAN_256)),
                TaskSafety::Mutating => ("[MUT ]", Color::Indexed(ORANGE_256)),
                TaskSafety::Destructive => ("[DEST]", Color::Indexed(RED_256)),
            };
            ListItem::new(Line::from(vec![
                Span::styled(
                    checked,
                    Style::default().fg(if app.is_batch_selected(t.id) {
                        Color::Green
                    } else {
                        Color::DarkGray
                    }),
                ),
                Span::styled(format!("{badge} "), Style::default().fg(color)),
                Span::raw(t.name),
            ]))
        })
        .collect();
    let mut task_state = ListState::default();
    if !filtered.is_empty() {
        task_state.select(Some(app.selected));
    }
    let tasks_title = if app.filter.is_empty() {
        format!(
            " Tasks — {} ({}){} ",
            app.current_category().label(),
            filtered.len(),
            if app.focus == FocusPane::Tasks {
                " [FOCUS]"
            } else {
                ""
            }
        )
    } else {
        format!(" Search '{}' ({}) ", app.filter, filtered.len())
    };
    let task_list = List::new(task_items)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(pane_border_style(app.focus == FocusPane::Tasks))
                .title(tasks_title),
        )
        .highlight_style(
            Style::default()
                .bg(Color::Indexed(236))
                .fg(Color::White)
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▸ ");
    frame.render_stateful_widget(task_list, columns[1], &mut task_state);

    // Right Pane: Details & Live Hive Inventory
    let mut detail_lines: Vec<Line> = Vec::new();
    if let Some(t) = filtered.get(app.selected) {
        let safety_color = match t.safety {
            TaskSafety::ReadOnly => Color::Indexed(CYAN_256),
            TaskSafety::Mutating => Color::Indexed(ORANGE_256),
            TaskSafety::Destructive => Color::Indexed(RED_256),
        };
        detail_lines.push(Line::from(vec![
            Span::styled("ID: ", Style::default().fg(Color::DarkGray)),
            Span::styled(
                t.id,
                Style::default()
                    .fg(Color::White)
                    .add_modifier(Modifier::BOLD),
            ),
            Span::raw("  "),
            Span::styled(
                format!("[{}]", t.safety.badge()),
                Style::default().fg(safety_color),
            ),
        ]));
        if let Some(arg) = t.requires_arg {
            detail_lines.push(Line::from(vec![
                Span::styled("Arg: ", Style::default().fg(Color::DarkGray)),
                Span::styled(arg, Style::default().fg(Color::Indexed(ORANGE_256))),
            ]));
        }
        detail_lines.push(Line::from(""));
        detail_lines.push(Line::from(t.summary));
        detail_lines.push(Line::from(""));
    } else {
        detail_lines.push(Line::from("No tasks match the active filter."));
        detail_lines.push(Line::from(""));
    }

    let show_hive = app.current_category() == TaskCategory::PythonHive
        || filtered
            .get(app.selected)
            .is_some_and(|t| t.id.starts_with("hive."));
    if show_hive {
        let inv = &app.hive_inventory;
        detail_lines.push(Line::from(Span::styled(
            "── Injected Hive Apps ──",
            Style::default()
                .fg(Color::Indexed(CYAN_256))
                .add_modifier(Modifier::BOLD),
        )));
        detail_lines.push(Line::from(vec![
            Span::styled(
                format!("Present ({}): ", inv.registered_present.len()),
                Style::default().fg(Color::Green),
            ),
            Span::raw(format_app_list(&inv.registered_present)),
        ]));
        detail_lines.push(Line::from(vec![
            Span::styled(
                format!("Orphaned ({}): ", inv.registered_orphaned.len()),
                Style::default().fg(Color::Indexed(ORANGE_256)),
            ),
            Span::raw(format_app_list(&inv.registered_orphaned)),
        ]));
        detail_lines.push(Line::from(vec![
            Span::styled(
                format!("Untracked ({}): ", inv.untracked_live.len()),
                Style::default().fg(Color::Indexed(CYAN_256)),
            ),
            Span::raw(format_app_list(&inv.untracked_live)),
        ]));
        detail_lines.push(Line::from(""));
    }

    detail_lines.push(Line::from(Span::styled(
        "── Runtime Config ──",
        Style::default().fg(Color::DarkGray),
    )));
    detail_lines.push(Line::from(format!(
        "Python: {} | Node: {} | Editor: {}",
        ctx.config.python_version, ctx.config.node_version, ctx.config.settings_editor
    )));
    detail_lines.push(Line::from(format!(
        "Config: {}",
        ctx.paths.config_file.display()
    )));

    let details = Paragraph::new(detail_lines)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(Style::default().fg(Color::DarkGray))
                .title(if show_hive {
                    " Details & Injected Hive Apps "
                } else {
                    " Details & Config "
                }),
        )
        .wrap(Wrap { trim: true });
    frame.render_widget(details, columns[2]);

    // 3. Bottom Scrollable Output Viewport with real wrapped-line math & Scrollbar
    render_output_panel(frame, vertical[2], app, ctx, false);

    // 4. Persistent Bottom Status & Keybinding Bar (2 rows)
    let status_style = if app.status_line.starts_with("ERR:") {
        Style::default().fg(Color::Indexed(RED_256))
    } else if app.status_line.starts_with("OK:") {
        Style::default().fg(Color::Green)
    } else if matches!(app.mode, UiMode::Running { .. }) {
        Style::default()
            .fg(Color::Indexed(CYAN_256))
            .add_modifier(Modifier::BOLD)
    } else {
        Style::default().fg(Color::Indexed(ORANGE_256))
    };
    let hints = match app.focus {
        FocusPane::Categories => {
            "Tab: Pane | ↑↓: Category | Enter: Tasks | y: Copy Log | m: Mouse Select/Scroll | H: Hive | c: Config | q: Quit"
        }
        FocusPane::Tasks => {
            "Tab: Pane | Space: Batch | Enter: Run | y: Copy Log | m: Mouse Select/Scroll | o: Full Log | H: Hive | c: Config"
        }
        FocusPane::Output => {
            "Tab: Pane | ↑↓/PgUp/PgDn: Scroll | g/G: Top/Tail | y: Copy Log | m: Mouse Select/Scroll | o: Fullscreen | q: Quit"
        }
    };
    let footer_lines = vec![
        Line::from(Span::styled(&app.status_line, status_style)),
        Line::from(Span::styled(
            hints,
            Style::default().fg(Color::Black).bg(Color::Indexed(245)),
        )),
    ];
    frame.render_widget(Paragraph::new(footer_lines), vertical[3]);

    // 5. Modal Overlays (Fullscreen Output, Native Config Editor, Confirm, InputArg, Search)
    match &app.mode {
        UiMode::FullscreenOutput
        | UiMode::Running {
            fullscreen_output: true,
            ..
        } => {
            let popup = centered_rect(96, 92, area);
            frame.render_widget(Clear, popup);
            render_output_panel(frame, popup, app, ctx, true);
        }
        UiMode::ConfigEditor(editor) => {
            draw_config_editor_modal(frame, area, editor, ctx);
        }
        UiMode::HiveManager(mgr) => {
            draw_hive_manager_modal(frame, area, mgr);
        }
        UiMode::ConfirmDestructive { tasks } => {
            let popup = centered_rect(64, 34, area);
            frame.render_widget(Clear, popup);
            let names: Vec<String> = tasks
                .iter()
                .map(|(id, name)| format!("• {name} ({id})"))
                .collect();
            let body = format!(
                "Confirm destructive execution:\n\n{}\n\nPress [y] to execute or [n]/[Esc] to cancel.",
                names.join("\n")
            );
            let p = Paragraph::new(body)
                .block(
                    Block::default()
                        .borders(Borders::ALL)
                        .border_style(Style::default().fg(Color::Indexed(RED_256)))
                        .title(" Confirm Destructive Operation "),
                )
                .wrap(Wrap { trim: true });
            frame.render_widget(p, popup);
        }
        UiMode::InputArg {
            task_name,
            prompt,
            buffer,
            ..
        } => {
            let popup = centered_rect(60, 25, area);
            frame.render_widget(Clear, popup);
            let p = Paragraph::new(format!(
                "Task: {task_name}\nEnter {prompt}:\n\n> {buffer}_\n\n[Enter] run  |  [Esc] cancel"
            ))
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_style(Style::default().fg(Color::Indexed(CYAN_256)))
                    .title(" Task Parameter "),
            )
            .wrap(Wrap { trim: true });
            frame.render_widget(p, popup);
        }
        UiMode::Search => {
            let popup = centered_rect(60, 20, area);
            frame.render_widget(Clear, popup);
            let p = Paragraph::new(format!(
                "Search tasks across all categories:\n\n/ {}_\n\n[Enter] apply  |  [Esc] clear",
                app.filter
            ))
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_style(Style::default().fg(Color::Indexed(CYAN_256)))
                    .title(" Filter Tasks "),
            );
            frame.render_widget(p, popup);
        }
        _ => {}
    }
}

fn render_output_panel(
    frame: &mut Frame,
    area: Rect,
    app: &mut TuiApp,
    ctx: &SuiteContext,
    fullscreen: bool,
) {
    // Reserve 2 columns for borders + 1 column for scrollbar
    let inner_width = area.width.saturating_sub(3).max(1) as usize;
    let inner_height = area.height.saturating_sub(2).max(1) as usize;
    app.layout.output_inner_width = inner_width;
    app.layout.output_inner_height = inner_height;

    let raw_lines = ctx.logger.recent_lines();
    let wrapped = wrap_log_lines(&raw_lines, inner_width);
    let total_rows = wrapped.len();
    let max_offset = total_rows.saturating_sub(inner_height);
    let clamped_offset = app.log_scroll_offset.min(max_offset);
    app.log_scroll_offset = clamped_offset;

    let end_idx = total_rows.saturating_sub(clamped_offset);
    let start_idx = end_idx.saturating_sub(inner_height);

    let visible_lines: Vec<Line> = wrapped[start_idx..end_idx]
        .iter()
        .map(|l| style_log_line(l))
        .collect();

    let scroll_tag = if clamped_offset == 0 {
        "AUTO-TAIL".to_string()
    } else {
        format!("SCROLL -{clamped_offset}/{max_offset}")
    };
    let title = if fullscreen {
        format!(
            " Fullscreen Output ({} lines / {} rows | {scroll_tag}) — ↑↓/PgUp/PgDn/Wheel: scroll | g/G: top/tail | Esc/o: close ",
            raw_lines.len(),
            total_rows
        )
    } else {
        format!(
            " Output ({} lines | {scroll_tag}){} — o: fullscreen | PgUp/PgDn/Wheel: scroll ",
            raw_lines.len(),
            if app.focus == FocusPane::Output {
                " [FOCUS]"
            } else {
                ""
            }
        )
    };

    let border_style = if fullscreen || app.focus == FocusPane::Output {
        pane_border_style(true)
    } else {
        Style::default().fg(Color::DarkGray)
    };

    let paragraph = Paragraph::new(visible_lines).block(
        Block::default()
            .borders(Borders::ALL)
            .border_style(border_style)
            .title(title),
    );
    frame.render_widget(paragraph, area);

    if max_offset > 0 {
        let scroll_pos = max_offset.saturating_sub(clamped_offset);
        let mut sb_state = ScrollbarState::new(max_offset.saturating_add(1)).position(scroll_pos);
        let scrollbar = Scrollbar::new(ScrollbarOrientation::VerticalRight)
            .begin_symbol(Some("▲"))
            .end_symbol(Some("▼"));
        let inner_area = Rect {
            x: area.x,
            y: area.y.saturating_add(1),
            width: area.width,
            height: area.height.saturating_sub(2),
        };
        frame.render_stateful_widget(scrollbar, inner_area, &mut sb_state);
    }
}

fn draw_config_editor_modal(
    frame: &mut Frame,
    area: Rect,
    editor: &ConfigEditorState,
    ctx: &SuiteContext,
) {
    let popup = centered_rect(90, 86, area);
    frame.render_widget(Clear, popup);

    let dirty_badge = if editor.dirty { " [MODIFIED]" } else { "" };
    let outer = Block::default()
        .borders(Borders::ALL)
        .border_style(Style::default().fg(Color::Indexed(CYAN_256)))
        .title(format!(
            " Interactive Config Editor — {}{} ",
            ctx.paths.config_file.display(),
            dirty_badge
        ));
    let inner = outer.inner(popup);
    frame.render_widget(outer, popup);

    let rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([Constraint::Min(8), Constraint::Length(3)])
        .split(inner);

    let cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(36), Constraint::Percentage(64)])
        .split(rows[0]);

    // Left: Config fields
    let field_items: Vec<ListItem> = ConfigFieldId::ALL
        .iter()
        .map(|f| {
            let badge = if f.is_scalar() {
                "[STR]".to_string()
            } else {
                let len = f.get_list(&editor.draft).map_or(0, <[String]>::len);
                format!("[{len:2}]")
            };
            ListItem::new(Line::from(vec![
                Span::styled(
                    format!("{badge} "),
                    Style::default().fg(Color::Indexed(CYAN_256)),
                ),
                Span::raw(f.label()),
            ]))
        })
        .collect();
    let mut field_state = ListState::default();
    field_state.select(Some(editor.field_idx));
    let fields_widget = List::new(field_items)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(pane_border_style(!editor.focus_items))
                .title(if !editor.focus_items {
                    " Fields [FOCUS] "
                } else {
                    " Fields "
                }),
        )
        .highlight_style(
            Style::default()
                .bg(Color::Indexed(236))
                .fg(Color::White)
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▸ ");
    frame.render_stateful_widget(fields_widget, cols[0], &mut field_state);

    // Right: Selected field value or list items
    let field = editor.current_field();
    let right_rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([Constraint::Length(4), Constraint::Min(4)])
        .split(cols[1]);

    let meta = Paragraph::new(vec![
        Line::from(vec![
            Span::styled("Key: ", Style::default().fg(Color::DarkGray)),
            Span::styled(
                field.key(),
                Style::default()
                    .fg(Color::Indexed(CYAN_256))
                    .add_modifier(Modifier::BOLD),
            ),
        ]),
        Line::from(field.description()),
    ])
    .block(Block::default().borders(Borders::ALL).title(" Field Info "))
    .wrap(Wrap { trim: true });
    frame.render_widget(meta, right_rows[0]);

    if let Some(val) = field.get_scalar(&editor.draft) {
        let display_val = match &editor.input {
            Some(ConfigInputMode::EditScalar { buffer }) => format!("> {buffer}_"),
            _ => val.to_string(),
        };
        let scalar_box = Paragraph::new(vec![
            Line::from(""),
            Line::from(Span::styled(
                display_val,
                Style::default()
                    .fg(Color::Green)
                    .add_modifier(Modifier::BOLD),
            )),
            Line::from(""),
            Line::from(Span::styled(
                "Press Enter or 'e' to edit value inline.",
                Style::default().fg(Color::DarkGray),
            )),
        ])
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(pane_border_style(
                    editor.focus_items || editor.input.is_some(),
                ))
                .title(" Value "),
        );
        frame.render_widget(scalar_box, right_rows[1]);
    } else if let Some(items) = field.get_list(&editor.draft) {
        let list_items: Vec<ListItem> = if items.is_empty() {
            vec![ListItem::new(Span::styled(
                "(empty — press 'a' to add an item)",
                Style::default().fg(Color::DarkGray),
            ))]
        } else {
            items
                .iter()
                .enumerate()
                .map(|(i, item)| {
                    if let Some(ConfigInputMode::EditListItem { index, buffer }) = &editor.input {
                        if *index == i {
                            return ListItem::new(Span::styled(
                                format!("> {buffer}_"),
                                Style::default()
                                    .fg(Color::Green)
                                    .add_modifier(Modifier::BOLD),
                            ));
                        }
                    }
                    ListItem::new(format!("• {item}"))
                })
                .collect()
        };
        let mut item_state = ListState::default();
        if !items.is_empty() {
            item_state.select(Some(editor.item_idx.min(items.len().saturating_sub(1))));
        }
        let items_widget = List::new(list_items)
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_style(pane_border_style(editor.focus_items))
                    .title(if editor.focus_items {
                        format!(" Items ({}) [FOCUS] ", items.len())
                    } else {
                        format!(" Items ({}) ", items.len())
                    }),
            )
            .highlight_style(
                Style::default()
                    .bg(Color::Indexed(236))
                    .fg(Color::White)
                    .add_modifier(Modifier::BOLD),
            )
            .highlight_symbol("▸ ");
        frame.render_stateful_widget(items_widget, right_rows[1], &mut item_state);
    }

    // Bottom prompt/notice bar
    let bottom_text = match &editor.input {
        Some(ConfigInputMode::AddListItem { buffer }) => {
            format!(
                "New item for '{}': > {buffer}_   (Enter: add | Esc: cancel)",
                field.key()
            )
        }
        Some(ConfigInputMode::EditScalar { buffer }) => {
            format!(
                "Edit '{}': > {buffer}_   (Enter: apply | Esc: cancel)",
                field.key()
            )
        }
        Some(ConfigInputMode::EditListItem { buffer, .. }) => {
            format!("Edit item: > {buffer}_   (Enter: apply | Esc: cancel)")
        }
        None => editor.notice.clone(),
    };
    let footer = Paragraph::new(bottom_text)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(Style::default().fg(if editor.dirty {
                    Color::Indexed(ORANGE_256)
                } else {
                    Color::DarkGray
                }))
                .title(" Controls: Enter/e:Edit | a:Add | d:Del | s:Save | r:Revert | Shift+E:$EDITOR | Esc:Close "),
        );
    frame.render_widget(footer, rows[1]);
}

fn draw_hive_manager_modal(frame: &mut Frame, area: Rect, mgr: &HiveManagerState) {
    let popup = centered_rect(82, 78, area);
    frame.render_widget(Clear, popup);

    let outer = Block::default()
        .borders(Borders::ALL)
        .border_style(Style::default().fg(Color::Indexed(CYAN_256)))
        .title(" Interactive Python Hive Manager (Adopt / Prune / Eject) ");
    let inner = outer.inner(popup);
    frame.render_widget(outer, popup);

    let rows = Layout::default()
        .direction(Direction::Vertical)
        .constraints([Constraint::Min(6), Constraint::Length(3)])
        .split(inner);

    let items: Vec<ListItem> = if mgr.entries.is_empty() {
        vec![ListItem::new(Span::styled(
            "(no registered or untracked Hive venvs found)",
            Style::default().fg(Color::DarkGray),
        ))]
    } else {
        mgr.entries
            .iter()
            .map(|e| {
                let (badge, color, hint) = match e.kind {
                    HiveEntryKind::Present => ("[PRESENT  ]", Color::Green, "press 'e' to eject"),
                    HiveEntryKind::Orphaned => (
                        "[ORPHANED ]",
                        Color::Indexed(ORANGE_256),
                        "press 'p' to prune from config.json",
                    ),
                    HiveEntryKind::Untracked => (
                        "[UNTRACKED]",
                        Color::Indexed(CYAN_256),
                        "press 'a' to adopt & bridge link",
                    ),
                };
                ListItem::new(Line::from(vec![
                    Span::styled(format!("{badge} "), Style::default().fg(color)),
                    Span::styled(
                        format!("{:<24} ", e.name),
                        Style::default()
                            .fg(Color::White)
                            .add_modifier(Modifier::BOLD),
                    ),
                    Span::styled(hint, Style::default().fg(Color::DarkGray)),
                ]))
            })
            .collect()
    };

    let mut state = ListState::default();
    if !mgr.entries.is_empty() {
        state.select(Some(mgr.selected.min(mgr.entries.len().saturating_sub(1))));
    }
    let list = List::new(items)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(pane_border_style(true))
                .title(format!(" Hive Entries ({}) ", mgr.entries.len())),
        )
        .highlight_style(
            Style::default()
                .bg(Color::Indexed(236))
                .fg(Color::White)
                .add_modifier(Modifier::BOLD),
        )
        .highlight_symbol("▸ ");
    frame.render_stateful_widget(list, rows[0], &mut state);

    let footer = Paragraph::new(mgr.notice.as_str()).block(
        Block::default()
            .borders(Borders::ALL)
            .border_style(Style::default().fg(Color::DarkGray))
            .title(" Quick Actions: a:Adopt | p:Prune | e:Eject | r:Refresh | Esc:Close "),
    );
    frame.render_widget(footer, rows[1]);
}

fn format_app_list(items: &[String]) -> String {
    if items.is_empty() {
        "(none)".into()
    } else {
        items.join(", ")
    }
}

fn style_log_line(line: &str) -> Line<'_> {
    let style = if line.contains("[FAIL]") || line.contains("[PSI]") {
        Style::default().fg(Color::Indexed(RED_256))
    } else if line.contains("[WARN]") || line.contains("[ERR]") {
        Style::default().fg(Color::Indexed(ORANGE_256))
    } else if line.contains("[OK]") {
        Style::default().fg(Color::Green)
    } else if line.contains("[OUT]") {
        Style::default().fg(Color::Gray)
    } else {
        Style::default().fg(Color::Indexed(CYAN_256))
    };
    Line::from(Span::styled(line, style))
}

fn centered_rect(percent_x: u16, percent_y: u16, area: Rect) -> Rect {
    let vertical = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Percentage((100 - percent_y) / 2),
            Constraint::Percentage(percent_y),
            Constraint::Percentage((100 - percent_y) / 2),
        ])
        .split(area);
    Layout::default()
        .direction(Direction::Horizontal)
        .constraints([
            Constraint::Percentage((100 - percent_x) / 2),
            Constraint::Percentage(percent_x),
            Constraint::Percentage((100 - percent_x) / 2),
        ])
        .split(vertical[1])[1]
}

#[cfg(test)]
mod tests {
    use super::*;
    use ndr0service_core::paths::SuitePaths;
    use tempfile::tempdir;

    #[test]
    fn wrap_log_lines_handles_ascii_utf8_and_empty_lines() {
        let raw = vec![
            "short".to_string(),
            "0123456789".to_string(),
            "• tool [linked]".to_string(),
            String::new(),
        ];
        let wrapped = wrap_log_lines(&raw, 5);
        assert_eq!(wrapped[0], "short");
        assert_eq!(wrapped[1], "01234");
        assert_eq!(wrapped[2], "56789");
        assert_eq!(wrapped[3], "• too");
        assert_eq!(wrapped[4], "l [li");
        assert_eq!(wrapped[5], "nked]");
        assert_eq!(wrapped[6], "");
    }

    #[test]
    fn log_scroll_clamps_and_follows_tail() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        let mut app = TuiApp::new(&ctx);

        let lines: Vec<String> = (0..25).map(|i| format!("line-{i}")).collect();
        let max_off = app.max_log_scroll(&lines, 40, 10);
        assert_eq!(max_off, 15);

        app.scroll_log_up(5, max_off);
        assert_eq!(app.log_scroll_offset, 5);
        app.scroll_log_up(100, max_off);
        assert_eq!(app.log_scroll_offset, 15);
        app.scroll_log_down(4);
        assert_eq!(app.log_scroll_offset, 11);
        app.scroll_log_bottom();
        assert_eq!(app.log_scroll_offset, 0);
    }

    #[test]
    fn multi_select_toggles_and_clears_batch() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let ctx = SuiteContext::init(paths, true, true).expect("init");
        let mut app = TuiApp::new(&ctx);

        let safe_task = app
            .tasks
            .iter()
            .find(|t| t.id == "hive.list")
            .cloned()
            .expect("hive.list");
        let arg_task = app
            .tasks
            .iter()
            .find(|t| t.id == "hive.inject")
            .cloned()
            .expect("hive.inject");

        assert!(app.toggle_batch_selection(&safe_task));
        assert!(app.is_batch_selected("hive.list"));
        assert!(!app.toggle_batch_selection(&arg_task));
        assert_eq!(app.selected_batch.len(), 1);
        app.clear_batch_selection();
        assert!(app.selected_batch.is_empty());
    }

    #[test]
    fn config_editor_edits_scalars_lists_and_persists_atomically() {
        let td = tempdir().expect("tempdir");
        let paths = SuitePaths::from_sandbox(td.path());
        let mut ctx = SuiteContext::init(paths, true, false).expect("init");
        let mut editor = ConfigEditorState::new(ctx.config.clone());

        // Edit scalar: node_version (index 2)
        editor.field_idx = 2;
        assert_eq!(editor.current_field(), ConfigFieldId::NodeVersion);
        editor.start_edit();
        editor.input = Some(ConfigInputMode::EditScalar {
            buffer: "22.12.0".into(),
        });
        editor.commit_input();
        assert_eq!(editor.draft.node_version, "22.12.0");
        assert!(editor.dirty);

        // Add & remove item in python_tools (index 3)
        editor.field_idx = 3;
        assert_eq!(editor.current_field(), ConfigFieldId::PythonTools);
        editor.start_add_item();
        editor.input = Some(ConfigInputMode::AddListItem {
            buffer: "ruff".into(),
        });
        editor.commit_input();
        assert!(editor.draft.python_tools.contains(&"ruff".to_string()));

        // Persist atomically and verify reload from disk
        editor.save_to_context(&mut ctx).expect("save_to_context");
        assert!(!editor.dirty);
        ctx.reload_config().expect("reload_config");
        assert_eq!(ctx.config.node_version, "22.12.0");
        assert!(ctx.config.python_tools.contains(&"ruff".to_string()));

        // Delete newly added item and save again
        editor.item_idx = editor
            .draft
            .python_tools
            .iter()
            .position(|x| x == "ruff")
            .expect("ruff idx");
        editor.delete_selected_item();
        assert!(!editor.draft.python_tools.contains(&"ruff".to_string()));
        editor.save_to_context(&mut ctx).expect("save after delete");
        ctx.reload_config().expect("reload after delete");
        assert!(!ctx.config.python_tools.contains(&"ruff".to_string()));
    }

    #[test]
    fn base64_encode_matches_rfc4648_vectors() {
        assert_eq!(base64_encode(b""), "");
        assert_eq!(base64_encode(b"f"), "Zg==");
        assert_eq!(base64_encode(b"fo"), "Zm8=");
        assert_eq!(base64_encode(b"foo"), "Zm9v");
        assert_eq!(base64_encode(b"4ndr0service-rs"), "NG5kcjBzZXJ2aWNlLXJz");
    }

    #[test]
    fn hive_manager_lists_present_orphaned_and_untracked_entries() {
        let inv = HiveInventory {
            registered_present: vec!["black".into()],
            registered_orphaned: vec!["flake8".into()],
            untracked_live: vec!["ruff".into()],
        };
        let mgr = HiveManagerState::from_inventory(&inv);
        assert_eq!(mgr.entries.len(), 3);
        assert_eq!(mgr.entries[0].kind, HiveEntryKind::Present);
        assert_eq!(mgr.entries[1].kind, HiveEntryKind::Orphaned);
        assert_eq!(mgr.entries[2].kind, HiveEntryKind::Untracked);
    }
}
