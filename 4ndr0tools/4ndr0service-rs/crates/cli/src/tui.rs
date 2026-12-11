use std::io;
use std::time::Duration;

use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use crossterm::execute;
use crossterm::terminal::{
    disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen,
};
use ndr0service_core::context::SuiteContext;
use ndr0service_core::error::{Result, ServiceError};
use ndr0service_core::execute_task_by_id;
use ndr0service_core::registry::{canonical_tasks, TaskCategory, TaskDescriptor, TaskSafety};
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, Clear, List, ListItem, ListState, Paragraph, Tabs, Wrap};
use ratatui::{Frame, Terminal};

#[derive(Debug, Clone, PartialEq, Eq)]
enum UiMode {
    Normal,
    Search,
    ConfirmDestructive {
        task_id: String,
        task_name: String,
    },
    InputArg {
        task_id: String,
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
}

impl TuiApp {
    fn new() -> Self {
        Self {
            tasks: canonical_tasks(),
            category_idx: 0,
            selected: 0,
            filter: String::new(),
            mode: UiMode::Normal,
            status_line: "Tab: category | /: filter | d: dry-run | Enter: execute | q: quit".into(),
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
}

/// Launch the `linutil`-style Ratatui TUI (category tabs, search filter, safety badges,
/// dry-run toggle, destructive confirmation modal, and live log viewport).
pub fn run_tui(ctx: &mut SuiteContext) -> Result<()> {
    enable_raw_mode().map_err(|e| ServiceError::io("enable_raw_mode", e))?;
    let mut stdout = io::stdout();
    execute!(stdout, EnterAlternateScreen)
        .map_err(|e| ServiceError::io("EnterAlternateScreen", e))?;

    let backend = CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend).map_err(|e| ServiceError::io("Terminal::new", e))?;

    let mut app = TuiApp::new();
    let run_result = event_loop(&mut terminal, &mut app, ctx);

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
        app.clamp_selection();
        terminal
            .draw(|frame| draw_ui(frame, app, ctx))
            .map_err(|e| ServiceError::io("terminal.draw", e))?;

        if !event::poll(Duration::from_millis(120))
            .map_err(|e| ServiceError::io("event::poll", e))?
        {
            continue;
        }
        let Event::Key(key) = event::read().map_err(|e| ServiceError::io("event::read", e))? else {
            continue;
        };
        if key.kind != KeyEventKind::Press {
            continue;
        }

        match &mut app.mode {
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
                                prompt: format!("Enter {arg_prompt} for '{}':", task.name),
                                buffer: String::new(),
                            };
                        } else if task.safety == TaskSafety::Destructive && !ctx.dry_run {
                            app.mode = UiMode::ConfirmDestructive {
                                task_id: task.id.to_string(),
                                task_name: task.name.to_string(),
                            };
                        } else {
                            dispatch_tui_task(app, ctx, task.id, None, true);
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
            UiMode::ConfirmDestructive { task_id, .. } => {
                let id_clone = task_id.clone();
                match key.code {
                    KeyCode::Char('y') | KeyCode::Char('Y') => {
                        app.mode = UiMode::Normal;
                        dispatch_tui_task(app, ctx, &id_clone, None, true);
                    }
                    KeyCode::Char('n') | KeyCode::Char('N') | KeyCode::Esc => {
                        app.mode = UiMode::Normal;
                        app.status_line = "Destructive operation cancelled.".into();
                    }
                    _ => {}
                }
            }
            UiMode::InputArg {
                task_id, buffer, ..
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
                    let arg_val = buffer.trim().to_string();
                    app.mode = UiMode::Normal;
                    if !arg_val.is_empty() {
                        dispatch_tui_task(app, ctx, &id_clone, Some(&arg_val), true);
                    }
                }
                _ => {}
            },
        }
    }
    Ok(())
}

fn dispatch_tui_task(
    app: &mut TuiApp,
    ctx: &mut SuiteContext,
    task_id: &str,
    arg: Option<&str>,
    force: bool,
) {
    match execute_task_by_id(ctx, task_id, arg, force) {
        Ok(()) => {
            app.status_line = format!("Completed '{task_id}' (dry_run={}).", ctx.dry_run);
        }
        Err(err) => {
            app.status_line = format!("Task '{task_id}' failed: {err}");
        }
    }
}

fn draw_ui(frame: &mut Frame, app: &TuiApp, ctx: &SuiteContext) {
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(3),
            Constraint::Min(10),
            Constraint::Length(8),
            Constraint::Length(2),
        ])
        .split(frame.area());

    // Header Tabs
    let titles: Vec<Line> = TaskCategory::all()
        .iter()
        .map(|c| Line::from(Span::raw(c.label())))
        .collect();
    let mode_tag = if ctx.dry_run { "DRY-RUN" } else { "LIVE" };
    let header_title = if app.filter.is_empty() {
        format!(" 4ndr0service-rs [{mode_tag}] ")
    } else {
        format!(" 4ndr0service-rs [{mode_tag}] Filter: {} ", app.filter)
    };
    let tabs = Tabs::new(titles)
        .select(app.category_idx)
        .block(Block::default().borders(Borders::ALL).title(header_title))
        .highlight_style(
            Style::default()
                .fg(Color::Cyan)
                .add_modifier(Modifier::BOLD),
        );
    frame.render_widget(tabs, chunks[0]);

    // Middle split: task list (left) + details (right)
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
                TaskSafety::Mutating => Color::Yellow,
                TaskSafety::Destructive => Color::Red,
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
                .add_modifier(Modifier::BOLD),
        );
    frame.render_stateful_widget(list, mid[0], &mut list_state);

    let detail_text = visible
        .get(app.selected)
        .map(|t| {
            format!(
                "ID: {}\nCategory: {}\nSafety: {}\nArg: {}\n\n{}",
                t.id,
                t.category.label(),
                t.safety.badge(),
                t.requires_arg.unwrap_or("none"),
                t.summary
            )
        })
        .unwrap_or_else(|| "No matching tasks.".to_string());
    let details = Paragraph::new(detail_text)
        .block(Block::default().borders(Borders::ALL).title(" Details "))
        .wrap(Wrap { trim: true });
    frame.render_widget(details, mid[1]);

    // Live log viewport
    let recent = ctx.logger.recent_lines();
    let tail_start = recent.len().saturating_sub(6);
    let log_body = recent[tail_start..].join("\n");
    let log_box = Paragraph::new(log_body)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .title(" Live Log Viewport "),
        )
        .wrap(Wrap { trim: false });
    frame.render_widget(log_box, chunks[2]);

    // Footer status
    let footer = Paragraph::new(app.status_line.as_str()).style(Style::default().fg(Color::Gray));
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
                    .style(Style::default().fg(Color::Red)),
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
                        .title(" Task Parameter "),
                )
                .wrap(Wrap { trim: true });
            frame.render_widget(modal, area);
        }
        UiMode::Normal | UiMode::Search => {}
    }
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
