use std::io;
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::thread;
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use crossterm::execute;
use crossterm::terminal::{
    disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen,
};
use ndr0service_core::config::SuiteConfig;
use ndr0service_core::context::SuiteContext;
use ndr0service_core::error::{Result, ServiceError};
use ndr0service_core::execute_task_by_id;
use ndr0service_core::registry::{canonical_tasks, TaskCategory, TaskDescriptor, TaskSafety};
use ndr0service_core::ui::{CYAN_256, ORANGE_256, RED_256};
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, Clear, List, ListItem, ListState, Paragraph, Tabs, Wrap};
use ratatui::{Frame, Terminal};

const SPINNER_FRAMES: &[&str] = &["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

#[derive(Debug)]
struct WorkerCompletion {
    task_id: String,
    task_name: String,
    elapsed: Duration,
    result: Result<()>,
    updated_config: SuiteConfig,
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum UiMode {
    Normal,
    Search,
    Running {
        task_id: String,
        task_name: String,
        started_at: Instant,
        spinner_tick: usize,
        cancel_requested: bool,
    },
    ConfirmDestructive {
        task_id: String,
        task_name: String,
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
    category_idx: usize,
    selected: usize,
    filter: String,
    mode: UiMode,
    status_line: String,
    /// Lines scrolled upward from the bottom of the Live Log Viewport (`0` = auto-follow tail).
    log_scroll_offset: usize,
    worker_rx: Option<Receiver<WorkerCompletion>>,
}

impl TuiApp {
    fn new() -> Self {
        Self {
            tasks: canonical_tasks(),
            category_idx: 0,
            selected: 0,
            filter: String::new(),
            mode: UiMode::Normal,
            status_line:
                "Tab: category | /: filter | d: dry-run | PgUp/PgDn: scroll log | Enter: run | q: quit"
                    .into(),
            log_scroll_offset: 0,
            worker_rx: None,
        }
    }

    fn current_category(&self) -> TaskCategory {
        let cats = TaskCategory::all();
        cats.get(self.category_idx)
            .copied()
            .unwrap_or(TaskCategory::Services)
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

    fn scroll_log_up(&mut self, step: usize, total_lines: usize) {
        self.log_scroll_offset = self
            .log_scroll_offset
            .saturating_add(step)
            .min(total_lines.saturating_sub(1));
    }

    fn scroll_log_down(&mut self, step: usize) {
        self.log_scroll_offset = self.log_scroll_offset.saturating_sub(step);
    }
}

/// Launch the `linutil`-style Ratatui TUI with non-blocking background execution,
/// live stdout/stderr log streaming, spinner + elapsed timer, live cancellation,
/// visible `.config` status, and high-contrast 256-color styling.
pub fn run_tui(ctx: &mut SuiteContext) -> Result<()> {
    enable_raw_mode().map_err(|e| ServiceError::io("enable_raw_mode", e))?;
    let mut stdout = io::stdout();
    execute!(stdout, EnterAlternateScreen)
        .map_err(|e| ServiceError::io("EnterAlternateScreen", e))?;

    let backend = CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend).map_err(|e| ServiceError::io("Terminal::new", e))?;

    let mut app = TuiApp::new();
    let run_result = event_loop(&mut terminal, &mut app, ctx);

    // Signal cancellation to any lingering worker before restoring terminal state
    ctx.request_cancel();
    let _ = disable_raw_mode();
    let _ = execute!(terminal.backend_mut(), LeaveAlternateScreen);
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
            task_name,
            cancel_requested,
            ..
        } = &mut app.mode
        {
            *spinner_tick = spinner_tick.wrapping_add(1);
            let frame_glyph = SPINNER_FRAMES[*spinner_tick % SPINNER_FRAMES.len()];
            let elapsed = format_elapsed(started_at.elapsed());
            if *cancel_requested {
                app.status_line = format!(
                    "{frame_glyph} CANCELLING '{task_name}' ({elapsed}) — waiting for process shutdown..."
                );
            } else {
                app.status_line = format!(
                    "{frame_glyph} RUNNING '{task_name}' ({elapsed}) | c/Esc: cancel | PgUp/PgDn: scroll log"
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
        let Event::Key(key) = event::read().map_err(|e| ServiceError::io("event::read", e))? else {
            continue;
        };
        if key.kind != KeyEventKind::Press {
            continue;
        }

        let total_log_lines = ctx.logger.recent_lines().len();

        match &mut app.mode {
            UiMode::Running {
                cancel_requested, ..
            } => match key.code {
                KeyCode::Char('c') | KeyCode::Esc => {
                    if !*cancel_requested {
                        *cancel_requested = true;
                        ctx.request_cancel();
                        ctx.logger.warn(
                            "Cancellation requested by operator (SIGTERM -> 3s -> SIGKILL)...",
                        );
                    }
                }
                KeyCode::PageUp | KeyCode::Char('[') => app.scroll_log_up(5, total_log_lines),
                KeyCode::PageDown | KeyCode::Char(']') => app.scroll_log_down(5),
                KeyCode::End => app.log_scroll_offset = 0,
                _ => {}
            },
            UiMode::Normal => match key.code {
                KeyCode::Char('q') | KeyCode::Esc => break,
                KeyCode::Tab | KeyCode::Right | KeyCode::Char('l') => {
                    let count = TaskCategory::all().len();
                    app.category_idx = (app.category_idx + 1) % count;
                    app.selected = 0;
                }
                KeyCode::BackTab | KeyCode::Left | KeyCode::Char('h') => {
                    let count = TaskCategory::all().len();
                    app.category_idx = (app.category_idx + count - 1) % count;
                    app.selected = 0;
                }
                KeyCode::Down | KeyCode::Char('j') => {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + 1) % len;
                    }
                }
                KeyCode::Up | KeyCode::Char('k') => {
                    let len = app.filtered_tasks().len();
                    if len > 0 {
                        app.selected = (app.selected + len - 1) % len;
                    }
                }
                KeyCode::PageUp | KeyCode::Char('[') => app.scroll_log_up(5, total_log_lines),
                KeyCode::PageDown | KeyCode::Char(']') => app.scroll_log_down(5),
                KeyCode::End => app.log_scroll_offset = 0,
                KeyCode::Char('/') => {
                    app.mode = UiMode::Search;
                }
                KeyCode::Char('d') => {
                    ctx.dry_run = !ctx.dry_run;
                    app.status_line = format!("Dry-run mode: {}", ctx.dry_run);
                }
                KeyCode::Enter => {
                    let chosen = app.filtered_tasks().get(app.selected).copied().cloned();
                    if let Some(task) = chosen {
                        if let Some(arg_prompt) = task.requires_arg {
                            app.mode = UiMode::InputArg {
                                task_id: task.id.to_string(),
                                task_name: task.name.to_string(),
                                prompt: format!("Enter {arg_prompt} for '{}':", task.name),
                                buffer: String::new(),
                            };
                        } else if task.safety == TaskSafety::Destructive && !ctx.dry_run {
                            app.mode = UiMode::ConfirmDestructive {
                                task_id: task.id.to_string(),
                                task_name: task.name.to_string(),
                            };
                        } else {
                            dispatch_tui_task(terminal, app, ctx, task.id, task.name, None, true)?;
                        }
                    }
                }
                _ => {}
            },
            UiMode::Search => match key.code {
                KeyCode::Esc | KeyCode::Enter => {
                    app.mode = UiMode::Normal;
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
            UiMode::ConfirmDestructive { task_id, task_name } => {
                let id_clone = task_id.clone();
                let name_clone = task_name.clone();
                match key.code {
                    KeyCode::Char('y') | KeyCode::Char('Y') => {
                        app.mode = UiMode::Normal;
                        dispatch_tui_task(terminal, app, ctx, &id_clone, &name_clone, None, true)?;
                    }
                    KeyCode::Char('n') | KeyCode::Char('N') | KeyCode::Esc => {
                        app.mode = UiMode::Normal;
                        app.status_line = "Destructive operation cancelled.".into();
                    }
                    _ => {}
                }
            }
            UiMode::InputArg {
                task_id,
                task_name,
                buffer,
                ..
            } => match key.code {
                KeyCode::Esc => {
                    app.mode = UiMode::Normal;
                }
                KeyCode::Backspace => {
                    buffer.pop();
                }
                KeyCode::Char(c) => {
                    buffer.push(c);
                }
                KeyCode::Enter => {
                    let id_clone = task_id.clone();
                    let name_clone = task_name.clone();
                    let arg_val = buffer.trim().to_string();
                    app.mode = UiMode::Normal;
                    if !arg_val.is_empty() {
                        dispatch_tui_task(
                            terminal,
                            app,
                            ctx,
                            &id_clone,
                            &name_clone,
                            Some(&arg_val),
                            true,
                        )?;
                    }
                }
                _ => {}
            },
        }
    }
    Ok(())
}

fn poll_worker(app: &mut TuiApp, ctx: &mut SuiteContext) {
    let outcome = match app.worker_rx.as_ref() {
        Some(rx) => match rx.try_recv() {
            Ok(done) => Some(done),
            Err(TryRecvError::Empty) => None,
            Err(TryRecvError::Disconnected) => {
                app.worker_rx = None;
                app.mode = UiMode::Normal;
                app.status_line = "Background task terminated unexpectedly.".into();
                return;
            }
        },
        None => None,
    };

    if let Some(done) = outcome {
        app.worker_rx = None;
        app.mode = UiMode::Normal;
        ctx.config = done.updated_config;
        ctx.reset_cancel();
        let elapsed = format_elapsed(done.elapsed);
        match done.result {
            Ok(()) => {
                ctx.logger.ok(format!(
                    "Task '{}' ({}) finished in {elapsed}.",
                    done.task_name, done.task_id
                ));
                app.status_line = format!(
                    "OK: '{}' completed in {elapsed} (dry_run={}).",
                    done.task_name, ctx.dry_run
                );
            }
            Err(ServiceError::Cancelled(reason)) => {
                ctx.logger.warn(format!(
                    "Task '{}' cancelled after {elapsed}: {reason}",
                    done.task_name
                ));
                app.status_line = format!("CANCELLED: '{}' after {elapsed}.", done.task_name);
            }
            Err(err) => {
                ctx.logger.fail(format!(
                    "Task '{}' failed after {elapsed}: {err}",
                    done.task_name
                ));
                app.status_line = format!("FAIL: '{}' ({elapsed}): {err}", done.task_name);
            }
        }
    }
}

fn dispatch_tui_task(
    terminal: &mut Terminal<CrosstermBackend<io::Stdout>>,
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
    task_id: &str,
    task_name: &str,
    arg: Option<&str>,
    force: bool,
) -> Result<()> {
    // Interactive terminal editor requires suspending raw mode & alternate screen
    if task_id == "config.edit" && !ctx.dry_run {
        let _ = disable_raw_mode();
        let _ = execute!(terminal.backend_mut(), LeaveAlternateScreen);
        let _ = terminal.show_cursor();

        let started = Instant::now();
        let res = execute_task_by_id(ctx, task_id, arg, force);

        enable_raw_mode().map_err(|e| ServiceError::io("enable_raw_mode", e))?;
        execute!(terminal.backend_mut(), EnterAlternateScreen)
            .map_err(|e| ServiceError::io("EnterAlternateScreen", e))?;
        terminal
            .clear()
            .map_err(|e| ServiceError::io("terminal.clear", e))?;

        let elapsed = format_elapsed(started.elapsed());
        match res {
            Ok(()) => {
                app.status_line = format!("OK: '{task_name}' completed in {elapsed}.");
            }
            Err(err) => {
                app.status_line = format!("FAIL: '{task_name}' ({elapsed}): {err}");
            }
        }
        return Ok(());
    }

    ctx.reset_cancel();
    app.log_scroll_offset = 0;
    ctx.logger.info(format!(
        "=== Starting '{task_name}' ({task_id}) [dry_run={}] ===",
        ctx.dry_run
    ));

    let (tx, rx) = mpsc::channel();
    let mut worker_ctx = ctx.clone();
    let id_owned = task_id.to_string();
    let name_owned = task_name.to_string();
    let arg_owned = arg.map(ToString::to_string);
    let started_at = Instant::now();

    thread::spawn(move || {
        let result = execute_task_by_id(&mut worker_ctx, &id_owned, arg_owned.as_deref(), force);
        let _ = tx.send(WorkerCompletion {
            task_id: id_owned,
            task_name: name_owned,
            elapsed: started_at.elapsed(),
            result,
            updated_config: worker_ctx.config,
        });
    });

    app.worker_rx = Some(rx);
    app.mode = UiMode::Running {
        task_id: task_id.to_string(),
        task_name: task_name.to_string(),
        started_at,
        spinner_tick: 0,
        cancel_requested: false,
    };
    Ok(())
}

fn draw_ui(frame: &mut Frame, app: &TuiApp, ctx: &SuiteContext) {
    let cyan = Color::Indexed(CYAN_256);
    let orange = Color::Indexed(ORANGE_256);
    let red = Color::Indexed(RED_256);

    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(3),
            Constraint::Min(10),
            Constraint::Length(10),
            Constraint::Length(2),
        ])
        .split(frame.area());

    // Header Tabs
    let titles: Vec<Line> = TaskCategory::all()
        .iter()
        .map(|c| Line::from(Span::raw(c.label())))
        .collect();
    let mode_tag = if ctx.dry_run { "DRY-RUN" } else { "LIVE" };
    let cfg_state = if ctx.paths.config_file.is_file() {
        "cfg:OK"
    } else {
        "cfg:MISSING"
    };
    let run_tag = match &app.mode {
        UiMode::Running {
            spinner_tick,
            started_at,
            ..
        } => {
            let glyph = SPINNER_FRAMES[*spinner_tick % SPINNER_FRAMES.len()];
            format!(" {glyph} BUSY {}", format_elapsed(started_at.elapsed()))
        }
        _ => String::new(),
    };
    let header_title = if app.filter.is_empty() {
        format!(" Ψ 4ndr0service-rs [{mode_tag} | {cfg_state}]{run_tag} ")
    } else {
        format!(
            " Ψ 4ndr0service-rs [{mode_tag} | {cfg_state}]{run_tag} Filter: {} ",
            app.filter
        )
    };
    let tabs = Tabs::new(titles)
        .select(app.category_idx)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(Style::default().fg(cyan))
                .title(header_title),
        )
        .highlight_style(Style::default().fg(cyan).add_modifier(Modifier::BOLD));
    frame.render_widget(tabs, chunks[0]);

    // Middle split: task list (left) + details/config status (right)
    let mid = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(55), Constraint::Percentage(45)])
        .split(chunks[1]);

    let visible = app.filtered_tasks();
    let items: Vec<ListItem> = visible
        .iter()
        .map(|t| {
            let badge_color = match t.safety {
                TaskSafety::ReadOnly => Color::Green,
                TaskSafety::Mutating => orange,
                TaskSafety::Destructive => red,
            };
            ListItem::new(Line::from(vec![
                Span::styled(
                    format!("[{:11}] ", t.safety.badge()),
                    Style::default().fg(badge_color),
                ),
                Span::raw(t.name),
            ]))
        })
        .collect();

    let mut list_state = ListState::default();
    if !visible.is_empty() {
        list_state.select(Some(app.selected));
    }
    let list = List::new(items)
        .block(Block::default().borders(Borders::ALL).title(" Tasks "))
        .highlight_style(
            Style::default()
                .bg(Color::DarkGray)
                .fg(cyan)
                .add_modifier(Modifier::BOLD),
        );
    frame.render_stateful_widget(list, mid[0], &mut list_state);

    let cfg_exists = if ctx.paths.config_file.is_file() {
        "present"
    } else {
        "missing"
    };
    let detail_text = visible
        .get(app.selected)
        .map(|t| {
            format!(
                "ID: {}\nCategory: {}\nSafety: {}\nArg: {}\n\n{}\n\nConfig: {} ({cfg_exists})\nEditor: {} | Python: {} | Node: {}\nLog: {}",
                t.id,
                t.category.label(),
                t.safety.badge(),
                t.requires_arg.unwrap_or("none"),
                t.summary,
                ctx.paths.config_file.display(),
                ctx.config.settings_editor,
                ctx.config.python_version,
                ctx.config.node_version,
                ctx.paths.log_file.display(),
            )
        })
        .unwrap_or_else(|| {
            format!(
                "No matching tasks.\n\nConfig: {} ({cfg_exists})\nLog: {}",
                ctx.paths.config_file.display(),
                ctx.paths.log_file.display()
            )
        });
    let details = Paragraph::new(detail_text)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .title(" Details & Config "),
        )
        .wrap(Wrap { trim: true });
    frame.render_widget(details, mid[1]);

    // Live log viewport with color coding and scroll support
    let recent = ctx.logger.recent_lines();
    let total_lines = recent.len();
    let viewport_rows = chunks[2].height.saturating_sub(2) as usize;
    let end_idx = total_lines.saturating_sub(app.log_scroll_offset);
    let start_idx = end_idx.saturating_sub(viewport_rows.max(1));

    let styled_lines: Vec<Line> = recent[start_idx..end_idx]
        .iter()
        .map(|line| {
            let style = if line.contains("[FAIL]") || line.contains("[PSI]") {
                Style::default().fg(red)
            } else if line.contains("[WARN]") || line.contains("[ERR]") {
                Style::default().fg(orange)
            } else if line.contains("[OK]") {
                Style::default().fg(Color::Green)
            } else if line.contains("[OUT]") {
                Style::default().fg(Color::Gray)
            } else {
                Style::default().fg(cyan)
            };
            Line::from(Span::styled(line.as_str(), style))
        })
        .collect();

    let log_title = if app.log_scroll_offset == 0 {
        format!(" Live Log Viewport ({total_lines} lines | LIVE) ")
    } else {
        format!(
            " Live Log Viewport ({total_lines} lines | -{} scrolled) ",
            app.log_scroll_offset
        )
    };
    let log_border_color = if matches!(app.mode, UiMode::Running { .. }) {
        cyan
    } else {
        Color::DarkGray
    };
    let log_box = Paragraph::new(styled_lines)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_style(Style::default().fg(log_border_color))
                .title(log_title),
        )
        .wrap(Wrap { trim: false });
    frame.render_widget(log_box, chunks[2]);

    // Footer status
    let footer_style = match &app.mode {
        UiMode::Running {
            cancel_requested: true,
            ..
        } => Style::default().fg(orange).add_modifier(Modifier::BOLD),
        UiMode::Running { .. } => Style::default().fg(cyan).add_modifier(Modifier::BOLD),
        _ if app.status_line.starts_with("FAIL:") => Style::default().fg(red),
        _ if app.status_line.starts_with("OK:") => Style::default().fg(Color::Green),
        _ => Style::default().fg(Color::Gray),
    };
    let footer = Paragraph::new(app.status_line.as_str()).style(footer_style);
    frame.render_widget(footer, chunks[3]);

    // Modals
    match &app.mode {
        UiMode::ConfirmDestructive { task_name, .. } => {
            let area = centered_rect(60, 28, frame.area());
            frame.render_widget(Clear, area);
            let modal = Paragraph::new(format!(
                "DESTRUCTIVE ACTION: {task_name}\n\nPress 'y' to execute or 'n' / Esc to cancel."
            ))
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .title(" Confirm Destructive Task ")
                    .style(Style::default().fg(red)),
            )
            .wrap(Wrap { trim: true });
            frame.render_widget(modal, area);
        }
        UiMode::InputArg { prompt, buffer, .. } => {
            let area = centered_rect(60, 28, frame.area());
            frame.render_widget(Clear, area);
            let modal = Paragraph::new(format!("{prompt}\n\n> {buffer}_"))
                .block(
                    Block::default()
                        .borders(Borders::ALL)
                        .border_style(Style::default().fg(cyan))
                        .title(" Task Parameter "),
                )
                .wrap(Wrap { trim: true });
            frame.render_widget(modal, area);
        }
        UiMode::Normal | UiMode::Search | UiMode::Running { .. } => {}
    }
}

fn format_elapsed(d: Duration) -> String {
    let total_secs = d.as_secs();
    let mins = total_secs / 60;
    let secs = total_secs % 60;
    let tenths = d.subsec_millis() / 100;
    format!("{mins:02}:{secs:02}.{tenths}")
}

fn centered_rect(percent_x: u16, percent_y: u16, r: Rect) -> Rect {
    let vert = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Percentage((100 - percent_y) / 2),
            Constraint::Percentage(percent_y),
            Constraint::Percentage((100 - percent_y) / 2),
        ])
        .split(r);
    Layout::default()
        .direction(Direction::Horizontal)
        .constraints([
            Constraint::Percentage((100 - percent_x) / 2),
            Constraint::Percentage(percent_x),
            Constraint::Percentage((100 - percent_x) / 2),
        ])
        .split(vert[1])[1]
}
