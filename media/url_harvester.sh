#!/usr/bin/env bash
#                
# 4ndr0666            === URL HARVESTER ===                 #
#
set -euo pipefail
#
# Strip redirect wrappers and tracking params from URLs.
# Reads URLs from stdin or file arguments. Outputs clean URLs.
#
# Usage:
#   cat urls.txt | ./sovereign-url-harvester.sh
#   ./sovereign-url-harvester.sh urls.txt
#   ./sovereign-url-harvester.sh --domain-only < urls.txt
#   ./sovereign-url-harvester.sh --unique < urls.txt
#


# ── CONFIG ────────────────────────────────────────────────────────
REDIRECT_PATTERNS=(
  'link\.zhihu\.com/\?target='
  '(?:www\.)?baidu\.com/link\?url='
  'www\.so\.com/link\?url='
  'safecheck/index\?url='
  '/redirect\?(?:url|target|to|dest)='
  '/go\?(?:url=)?(https?://)'
  '/out\?(?:url|target)='
  '/away\?(?:url|target)='
  '/click\?(?:url|u|redirect)='
  '/visit\?(?:url|link|goto)='
  '/jump\?(?:url|target)='
  '/proxy\?(?:url|src)='
  '/fetch\?(?:url|u)='
  '/r/(https?://)'
  '/t\?(?:url|link|to)='
  '/l/(https?://)'
)

TRACKING_PARAMS=(
  'utm_source' 'utm_medium' 'utm_campaign' 'utm_term'
  'utm_content' 'utm_id' 'ref' 'source' 'spm' 'spm_id_from'
  'from' 'share_token' 'share_source' 'share_medium'
  'fbclid' 'gclid' 'twclid' 'igshid' 'mc_cid' 'mc_eid'
  'scene' 'subscene' 'sfvd' 'vd' 'vdsource' 'dv' 'dvd'
  'chksm' 'sign' 'timestamp' 'nonce'
)

# ── FLAGS ─────────────────────────────────────────────────────────
DOMAIN_ONLY=false
UNIQUE=false
VERBOSE=false
OUTPUT_FILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain-only) DOMAIN_ONLY=true; shift ;;
    --unique)      UNIQUE=true; shift ;;
    --verbose)     VERBOSE=true; shift ;;
    --output)      OUTPUT_FILE="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--domain-only] [--unique] [--verbose] [--output FILE] [FILES...]"
      echo "  Reads URLs from files or stdin, strips redirects and tracking."
      exit 0 ;;
    *) shift ;;
  esac
done

# ── FUNCTIONS ─────────────────────────────────────────────────────
strip_redirect() {
  local url="$1"

  for pattern in "${REDIRECT_PATTERNS[@]}"; do
    if echo "$url" | grep -qP "$pattern"; then
      # Extract the URL after the pattern
      local extracted
      extracted=$(echo "$url" | grep -oP "(?:${pattern})([^&]+)" | head -1)
      if [[ -n "$extracted" ]]; then
        # URL-decode (handle nested encoding)
        local prev=""
        local decoded="$extracted"
        while [[ "$decoded" != "$prev" ]]; do
          prev="$decoded"
          decoded=$(echo "$decoded" | python3 -c 'import sys,urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))' 2>/dev/null || echo "$decoded")
        done
        echo "$decoded"
        return
      fi
    fi
  done
  echo "$url"
}

strip_tracking() {
  local url="$1"
  local result="$url"

  for param in "${TRACKING_PARAMS[@]}"; do
    # Remove ?param=value or &param=value
    result=$(echo "$result" | sed -E "s/[?&]${param}=[^&]*//g")
    # Clean up leading ? or & if empty
    result=$(echo "$result" | sed -E 's/\?&/\?/g; s/&\&/\&/g')
    # Remove trailing ? or &
    result=$(echo "$result" | sed -E 's/[?&]$//')
  done

  echo "$result"
}

extract_domain() {
  local url="$1"
  echo "$url" | grep -oP 'https?://[^/]+' || echo "$url"
}

# ── MAIN ──────────────────────────────────────────────────────────
declare -A seen_urls
output_lines=()

while IFS= read -r line; do
  # Skip empty lines and comments
  [[ -z "$line" || "$line" == \#* ]] && continue

  original="$line"
  cleaned=$(strip_redirect "$line")
  cleaned=$(strip_tracking "$cleaned")

  if [[ "$DOMAIN_ONLY" == true ]]; then
    cleaned=$(extract_domain "$cleaned")
  fi

  if [[ "$UNIQUE" == true ]]; then
    if [[ -z "${seen_urls[$cleaned]+x}" ]]; then
      seen_urls[$cleaned]=1
      output_lines+=("$cleaned")
      if [[ "$VERBOSE" == true ]]; then
        echo "  [KEEP] $cleaned" >&2
      fi
    else
      if [[ "$VERBOSE" == true ]]; then
        echo "  [DUP]  $cleaned" >&2
      fi
    fi
  else
    output_lines+=("$cleaned")
  fi
done

# ── OUTPUT ────────────────────────────────────────────────────────
if [[ -n "$OUTPUT_FILE" ]]; then
  printf '%s\n' "${output_lines[@]}" > "$OUTPUT_FILE"
  echo "Wrote ${#output_lines[@]} URLs to $OUTPUT_FILE" >&2
else
  printf '%s\n' "${output_lines[@]}"
fi
