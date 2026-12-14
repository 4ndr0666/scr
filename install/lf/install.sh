#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
CFG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
LF_DIR="$CFG_HOME/lf"
TOOLS_DIR="$CFG_HOME/4ndr0tools/lf"
BIN_DIR="$HOME/.local/bin"
DRY_RUN=0

for arg in "$@"; do
	case "$arg" in
		--dry-run|-n) DRY_RUN=1 ;;
		--help|-h)
			printf 'Usage: %s [--dry-run]\n' "$0"
			exit 0
			;;
		*)
			printf 'install.sh: unknown option: %s\n' "$arg" >&2
			exit 2
			;;
	esac
done

BACKUP_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/lf-bundle-backup-$(date +%Y%m%d-%H%M%S)"
BACKED_UP=0

backup_if_exists() {
	target="$1"
	if [ -e "$target" ] || [ -L "$target" ]; then
		if [ "$DRY_RUN" -eq 1 ]; then
			printf '[dry-run] backup %s -> %s\n' "$target" "$BACKUP_DIR"
			return 0
		fi
		mkdir -p -- "$BACKUP_DIR"
		cp -a -- "$target" "$BACKUP_DIR/"
		BACKED_UP=1
	fi
}

install_file() {
	src="$1"
	dst="$2"
	mode="$3"
	backup_if_exists "$dst"
	if [ "$DRY_RUN" -eq 1 ]; then
		printf '[dry-run] install -m %s %s -> %s\n' "$mode" "$src" "$dst"
		return 0
	fi
	mkdir -p -- "$(dirname -- "$dst")"
	install -m "$mode" -- "$src" "$dst"
	printf '  [OK] %s (mode %s)\n' "$dst" "$mode"
}

install_file "$SCRIPT_DIR/config/lf/lfrc" "$LF_DIR/lfrc" 644
install_file "$SCRIPT_DIR/config/lf/scope" "$LF_DIR/scope" 755
install_file "$SCRIPT_DIR/config/lf/cleaner" "$LF_DIR/cleaner" 755
install_file "$SCRIPT_DIR/config/lf/icons" "$LF_DIR/icons" 644
install_file "$SCRIPT_DIR/config/4ndr0tools/lf/bookmarks.py" "$TOOLS_DIR/bookmarks.py" 755
install_file "$SCRIPT_DIR/config/4ndr0tools/lf/shortcuts.py" "$TOOLS_DIR/shortcuts.py" 755
install_file "$SCRIPT_DIR/local/bin/lfub" "$BIN_DIR/lfub" 755
install_file "$SCRIPT_DIR/local/bin/shortcuts" "$BIN_DIR/shortcuts" 755

# Retire dead legacy ~/.config/lf/shortcutrc (lfrc sources ~/.config/zsh/lf-shortcutrc)
LEGACY_RC="$LF_DIR/shortcutrc"
if [ -e "$LEGACY_RC" ] || [ -L "$LEGACY_RC" ]; then
	backup_if_exists "$LEGACY_RC"
	if [ "$DRY_RUN" -eq 1 ]; then
		printf '[dry-run] remove dead legacy %s (backed up)\n' "$LEGACY_RC"
	else
		rm -f -- "$LEGACY_RC"
		printf '  [RETIRED] %s (archived in backup)\n' "$LEGACY_RC"
	fi
fi

if [ "$DRY_RUN" -eq 0 ] && [ "$BACKED_UP" -eq 1 ]; then
	printf 'Backup saved to: %s\n' "$BACKUP_DIR"
fi
printf 'Install complete.\n'
