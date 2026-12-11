//! Original terminal palette, status formatters, and ANSI CSI sanitizer for `4ndr0service-rs`.

/// ANSI 256-color index for primary accent cyan.
pub const CYAN_256: u8 = 51;
/// ANSI 256-color index for critical/error red.
pub const RED_256: u8 = 196;
/// ANSI 256-color index for warning amber/orange.
pub const ORANGE_256: u8 = 208;

pub const ANSI_CYAN: &str = "\x1b[38;5;51m";
pub const ANSI_BOLD_CYAN: &str = "\x1b[1;36m";
pub const ANSI_RED: &str = "\x1b[38;5;196m";
pub const ANSI_ORANGE: &str = "\x1b[38;5;208m";
pub const ANSI_GREEN: &str = "\x1b[0;32m";
pub const ANSI_DIM: &str = "\x1b[2m";
pub const ANSI_RESET: &str = "\x1b[0m";

/// Render a framed terminal section header.
pub fn header_banner(title: &str) -> String {
    let label = if title.trim().is_empty() {
        "4NDR0SERVICE-RS"
    } else {
        title.trim()
    };
    let bar = "═".repeat(label.chars().count() + 8);
    format!(
        "{ANSI_CYAN}╔{bar}╗{ANSI_RESET}\n{ANSI_CYAN}║{ANSI_RESET}  {ANSI_BOLD_CYAN}:: {label} ::{ANSI_RESET}  {ANSI_CYAN}║{ANSI_RESET}\n{ANSI_CYAN}╚{bar}╝{ANSI_RESET}"
    )
}

/// Render a concise status divider banner.
pub fn ready_banner(status: &str) -> String {
    let label = if status.trim().is_empty() {
        "READY :: 4NDR0SERVICE-RS"
    } else {
        status.trim()
    };
    format!("\n{ANSI_CYAN}━━ [ {label} ] ━━{ANSI_RESET}\n")
}

/// Format an operational dispatch line.
pub fn format_op(msg: &str) -> String {
    format!("{ANSI_CYAN}▸{ANSI_RESET} [{ANSI_BOLD_CYAN}RUN{ANSI_RESET}]  {msg}")
}

/// Format a success line.
pub fn format_ok(msg: &str) -> String {
    format!("{ANSI_GREEN}✔{ANSI_RESET} [{ANSI_GREEN}OK{ANSI_RESET}]   {msg}")
}

/// Format a warning line.
pub fn format_warn(msg: &str) -> String {
    format!("{ANSI_ORANGE}!{ANSI_RESET} [{ANSI_ORANGE}WARN{ANSI_RESET}] {msg}")
}

/// Format an error line.
pub fn format_err(msg: &str) -> String {
    format!("{ANSI_RED}✘{ANSI_RESET} [{ANSI_RED}FAIL{ANSI_RESET}] {msg}")
}

/// Strip ANSI CSI escape sequences and carriage returns so disk logs and TUI cells remain clean.
pub fn strip_ansi(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut chars = input.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            if chars.peek() == Some(&'[') {
                chars.next();
                for next in chars.by_ref() {
                    if ('@'..='~').contains(&next) {
                        break;
                    }
                }
            }
        } else if c != '\r' {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn banners_and_strip_ansi_produce_clean_output() {
        let hdr = header_banner("4NDR0SERVICE-RS");
        assert!(hdr.contains("4NDR0SERVICE-RS"));
        assert!(ready_banner("").contains("READY :: 4NDR0SERVICE-RS"));
        assert!(format_op("init").contains("RUN"));
        assert!(format_ok("done").contains("OK"));
        assert!(format_warn("careful").contains("WARN"));
        assert!(format_err("boom").contains("FAIL"));
        assert_eq!(strip_ansi(&format_ok("clean")), "✔ [OK]   clean");
    }
}
