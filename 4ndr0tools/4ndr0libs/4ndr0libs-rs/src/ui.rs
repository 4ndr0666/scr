//! Verbatim Rust port of `4ndr0tools/4ndr0libs/4ndr0libs-bash` UI & branding primitives.

/// ANSI 256-color index for 4ndr0666os signature cyan (`\033[38;5;51m`).
pub const CYAN_256: u8 = 51;
/// ANSI 256-color index for fatal red (`\033[38;5;196m`).
pub const RED_256: u8 = 196;
/// ANSI 256-color index for caution orange (`\033[38;5;208m`).
pub const ORANGE_256: u8 = 208;

pub const ANSI_CYAN: &str = "\x1b[38;5;51m";
pub const ANSI_GLOW: &str = "\x1b[1;36m";
pub const ANSI_RED: &str = "\x1b[38;5;196m";
pub const ANSI_ORANGE: &str = "\x1b[38;5;208m";
pub const ANSI_GREEN: &str = "\x1b[0;32m";
pub const ANSI_DIM: &str = "\x1b[2m";
pub const ANSI_RESET: &str = "\x1b[0m";

pub const FRAME_TOP: &str = "┌────────────────────────────────────────────────────────────┐";
pub const FRAME_BTM: &str = "└────────────────────────────────────────────────────────────┘";

/// Render the canonical `4ndr0libs-bash` framed header banner.
pub fn header_banner(title: &str) -> String {
    let label = if title.trim().is_empty() {
        "4NDR0SCRIPT"
    } else {
        title.trim()
    };
    format!(
        "{ANSI_CYAN}{FRAME_TOP}{ANSI_RESET}\n{ANSI_CYAN}│{ANSI_RESET}   {ANSI_GLOW}💀 Ψ • - ⦑ {label} ⦒ - • Ψ 💀{ANSI_RESET}   {ANSI_CYAN}│{ANSI_RESET}\n{ANSI_CYAN}{FRAME_BTM}{ANSI_RESET}"
    )
}

/// Render the canonical `4ndr0libs-bash` ready divider line.
pub fn ready_banner(status: &str) -> String {
    let label = if status.trim().is_empty() {
        "SYSTEM READY : 4NDR0666OS SECURITY ACTIVE"
    } else {
        status.trim()
    };
    format!("\n{ANSI_CYAN}─── [ {label} ] ───{ANSI_RESET}\n")
}

/// Format an operational log line matching `log_op` in `4ndr0libs-bash`.
pub fn format_op(msg: &str) -> String {
    format!(" {ANSI_CYAN}Ψ{ANSI_RESET} [{ANSI_GLOW}SYSTEM{ANSI_RESET}] :: {msg}")
}

/// Format a success log line matching `log_ok` in `4ndr0libs-bash`.
pub fn format_ok(msg: &str) -> String {
    format!(" {ANSI_CYAN}Ψ{ANSI_RESET} [{ANSI_GLOW}ACTIVE{ANSI_RESET}] :: {msg}")
}

/// Format a warning log line matching `log_warn` in `4ndr0libs-bash`.
pub fn format_warn(msg: &str) -> String {
    format!(" {ANSI_CYAN}!{ANSI_RESET} [{ANSI_ORANGE}CAUTION{ANSI_RESET}] :: {msg}")
}

/// Format a fatal error log line matching `log_err` in `4ndr0libs-bash`.
pub fn format_err(msg: &str) -> String {
    format!(" {ANSI_RED}✘{ANSI_RESET} [{ANSI_RED}FATAL{ANSI_RESET}]  :: {msg}")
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
    fn banners_and_log_formatters_preserve_4ndr0libs_bash_tokens() {
        let hdr = header_banner("4NDR0SERVICE");
        assert!(hdr.contains("4NDR0SERVICE"));
        assert!(hdr.contains(FRAME_TOP));
        assert!(hdr.contains(FRAME_BTM));

        assert!(format_op("init").contains("SYSTEM"));
        assert!(format_ok("done").contains("ACTIVE"));
        assert!(format_warn("careful").contains("CAUTION"));
        assert!(format_err("boom").contains("FATAL"));
        assert!(ready_banner("").contains("4NDR0666OS SECURITY ACTIVE"));

        assert_eq!(strip_ansi(&format_ok("clean")), " Ψ [ACTIVE] :: clean");
    }
}
