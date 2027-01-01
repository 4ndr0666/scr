#!/usr/bin/env zsh
emulate -L zsh
setopt errexit nounset pipefail

typeset MODE="sync"
typeset PREFS=""
typeset -i INCLUDE_TIER4="${INCLUDE_TIER4:-0}"
typeset -i INCLUDE_TIER5="${INCLUDE_TIER5:-0}"
typeset tmp=""

usage() {
  cat <<'EOF'
Usage: thorium-blocklist-sync [--sync | --prune | --prune-all] [PREFS_PATH]

Modes:
  --sync        Merge selected tiers into Preferences (default)
  --prune       Remove selected tiers' managed patterns (alias: --uninstall)
  --prune-all   Remove all managed patterns across Tiers 1-5
  -h, --help    Show this help

Environment:
  INCLUDE_TIER4=1   Include Tier 4 (attribution, identity, feature flags, chat)
  INCLUDE_TIER5=1   Include Tier 5 (CMP / consent gatekeepers)
EOF
}

while (( $# > 0 )); do
  case "$1" in
    --sync)               MODE="sync"; shift ;;
    --prune|--uninstall)  MODE="prune"; shift ;;
    --prune-all)          MODE="prune"; INCLUDE_TIER4=1; INCLUDE_TIER5=1; shift ;;
    -h|--help)            usage; exit 0 ;;
    --)                   shift; break ;;
    -*)                   print -u2 "ERR: unknown option: $1"; usage >&2; exit 2 ;;
    *)                    PREFS="$1"; shift ;;
  esac
done

if (( $# > 0 )) && [[ -z "$PREFS" ]]; then
  PREFS="$1"
fi
PREFS="${PREFS:-$HOME/.config/thorium/Default/Preferences}"

cleanup() {
  [[ -n "$tmp" && -e "$tmp" ]] && rm -f -- "$tmp"
}
trap cleanup EXIT INT TERM

for bin in jq pgrep sha256sum mktemp cp mv chmod; do
  command -v "$bin" >/dev/null 2>&1 || { print -u2 "ERR: missing dependency: $bin"; exit 1; }
done

[[ -f "$PREFS" ]] || { print -u2 "ERR: Preferences not found: $PREFS"; exit 1; }

if pgrep -x thorium-browser >/dev/null 2>&1 || pgrep -f '/opt/thorium-browser/thorium-browser' >/dev/null 2>&1; then
  print -u2 "ABORT: Thorium is running. Close all instances first so exit-flush cannot overwrite Preferences."
  exit 1
fi

# Tiers 1-3: Analytics, Tag Managers, Beacons/RUM/Replay, Ad/RTB/Header Bidding (low false-positive)
IFS= read -r -d '' PATTERNS <<'EOF' || true
*lytics*
*googletagmanager*
*google-analytics*
*gtag/js*
*gtm.js*
*matomo*
*piwik*
*plausible.io*
*umami.is*
*umami.js*
*mixpanel*
*amplitude*
*cdn.segment*
*api.segment.io*
*segment.com/analytics*
*rudderstack*
*rudderlabs*
*posthog*
*heapanalytics*
*heap-api*
*kissmetrics*
*chartbeat*
*quantserve*
*scorecardresearch*
*comscore*
*omniture*
*2o7.net*
*demdex.net*
*omtrdc.net*
*adobedtm*
*clarity.ms*
*mc.yandex*
*hm.baidu*
*statcounter*
*getclicky*
*snowplow*
*pendo.io*
*hs-analytics*
*hs-scripts*
*hs-banner*
*hsadspixel*
*marketo*
*mktoresp*
*pardot*
*tealium*
*tiqcdn*
*ensighten*
*beacon*
*telemetry*
*/g/collect*
*/j/collect*
*/r/collect*
*browser-intake*
*datadoghq*
*dd-rum*
*nr-data.net*
*newrelic*
*ingest.sentry*
*sentry.io/api/*
*bugsnag*
*rollbar*
*raygun*
*trackjs*
*logrocket*
*lr-ingest*
*fullstory*
*hotjar*
*mouseflow*
*crazyegg*
*luckyorange*
*smartlook*
*inspectlet*
*quantummetric*
*contentsquare*
*dynatrace*
*appdynamics*
*elastic-apm*
*opentelemetry*
*/otel/*
*pixel.wp.com*
*fbevents*
*snap.licdn.com*
*px.ads.linkedin*
*ads-twitter*
*static.ads-twitter*
*t.co/i/adsct*
*ct.pinterest*
*bat.bing.com*
*analytics.tiktok*
*sc-static.net*
*tr.snapchat*
*redditstatic.com/ads*
*alb.reddit.com*
*doubleclick*
*googlesyndication*
*googleadservices*
*adservice.google*
*pagead*
*securepubads*
*pubads.g.doubleclick*
*gpt.js*
*amazon-adsystem*
*criteo*
*taboola*
*outbrain*
*pubmatic*
*rubiconproject*
*openx.net*
*adnxs.com*
*appnexus*
*casalemedia*
*indexww*
*lijit.com*
*sovrn*
*sharethrough*
*triplelift*
*bidswitch*
*prebid*
*pbjs*
*adsrvr.org*
*thetradedesk*
*mediavine*
*adthrive*
*raptive*
*ezoic*
*revcontent*
*mgid.com*
*moatads*
*doubleverify*
*adsafeprotected*
*teads.tv*
*spotxchange*
*springserve*
*smartadserver*
*yieldmo*
*33across*
*gumgum*
*kargo.com*
*media.net*
*propellerads*
*popads*
*exoclick*
*juicyads*
*trafficjunky*
EOF

# Tier 4 (opt-in): Attribution, Identity Graphs, Feature Flags, Chat Widgets, FB SDK
if (( INCLUDE_TIER4 )); then
  IFS= read -r -d '' _t4 <<'EOF' || true
*connect.facebook.net*
*branch.io*
*app.link*
*appsflyer*
*adjust.com*
*kochava*
*singular.net*
*optimizely*
*visualwebsiteoptimizer*
*vwo.com*
*abtasty*
*kameleoon*
*launchdarkly*
*split.io*
*statsig*
*braze.com*
*appboy*
*onesignal*
*clevertap*
*moengage*
*iterable*
*klaviyo*
*customer.io*
*mparticle*
*bluekai*
*krxd.net*
*lotame*
*crwdcntrl*
*rlcdn.com*
*liveramp*
*id5-sync*
*uidapi*
*tapad*
*zeotap*
*permutive*
*bounceexchange*
*attn.tv*
*attentivemobile*
*intercom.io*
*intercomcdn*
*drift.com*
EOF
  PATTERNS+=$'\n'"$_t4"
fi

# Tier 5 (opt-in): CMP / Consent Gatekeepers (can stall modals awaiting consent callbacks)
if (( INCLUDE_TIER5 )); then
  IFS= read -r -d '' _t5 <<'EOF' || true
*onetrust*
*cookielaw.org*
*cookiebot*
*trustarc*
*didomi*
*usercentrics*
*sourcepoint*
*sp-prod.net*
*osano*
*termly.io*
*iubenda*
*transcend.io*
EOF
  PATTERNS+=$'\n'"$_t5"
fi

# Fail-closed schema check + idempotency probe before writing or backing up
typeset meta before delta was_enabled
meta="$(jq -r --arg mode "$MODE" --arg raw "$PATTERNS" '
  ($raw | split("\n") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0 and (startswith("#") | not))) | unique) as $inc
  | ((.devtools.preferences.networkBlockedPatterns // "[]")
      | if type == "string" then fromjson else error("networkBlockedPatterns is not a JSON string") end
      | if type == "array" then . else error("networkBlockedPatterns did not decode to an array") end
    ) as $ex
  | ($ex | length) as $before
  | (if $mode == "sync" then
       ($inc | map(select(. as $u | ($ex | any(.url == $u)) | not)) | length)
     else
       ($ex | map(select(.url as $u | ($inc | index($u)) != null)) | length)
     end) as $delta
  | ((.devtools.preferences.requestBlockingEnabled // "false") | tostring) as $en
  | "\($before)\t\($delta)\t\($en)"
' "$PREFS")"

IFS=$'\t' read -r before delta was_enabled <<< "$meta"

if [[ "$MODE" == "sync" ]]; then
  if (( delta == 0 )) && [[ "$was_enabled" == "true" ]]; then
    print "NOOP: $PREFS already contains all selected patterns ($before total) and requestBlockingEnabled=true."
    exit 0
  fi
else
  if (( delta == 0 )); then
    print "NOOP: $PREFS contains 0 managed patterns from the selected tier(s) ($before custom/other rules preserved)."
    exit 0
  fi
fi

# Automatic timestamped backup (only created when mutating)
typeset -r BACKUP="${PREFS}.bak.$(date +%Y%m%d-%H%M%S)"
cp -a -- "$PREFS" "$BACKUP"

# Atomic compact write + post-write structural verification
tmp="$(mktemp "${PREFS}.tmp.XXXXXX")"
jq -c --arg mode "$MODE" --arg raw "$PATTERNS" '
  ($raw | split("\n") | map(gsub("^\\s+|\\s+$"; "")) | map(select(length > 0 and (startswith("#") | not))) | unique) as $inc
  | ((.devtools.preferences.networkBlockedPatterns // "[]") | fromjson) as $ex
  | (if $mode == "sync" then
       (reduce $inc[] as $u ($ex; if any(.[]; .url == $u) then . else . + [{url: $u, enabled: true}] end))
     else
       ($ex | map(select(.url as $u | ($inc | index($u)) == null)))
     end) as $next
  | .devtools.preferences.networkBlockedPatterns = ($next | tojson)
  | .devtools.preferences.requestBlockingEnabled = (
      if $mode == "sync" then "true"
      elif ($next | length) == 0 then "false"
      else (.devtools.preferences.requestBlockingEnabled // "false")
      end
    )
' "$PREFS" > "$tmp"

typeset -i expected
if [[ "$MODE" == "sync" ]]; then
  expected=$(( before + delta ))
else
  expected=$(( before - delta ))
fi

typeset -i actual
actual="$(jq -r '.devtools.preferences.networkBlockedPatterns | fromjson | length' "$tmp")"
if (( actual != expected )); then
  print -u2 "ERR: count mismatch after $MODE (expected=$expected, actual=$actual); original untouched."
  exit 1
fi

chmod --reference="$PREFS" -- "$tmp"
mv -f -- "$tmp" "$PREFS"
tmp=""

if [[ "$MODE" == "sync" ]]; then
  print "OK: synced into $PREFS"
  print "  backup : $BACKUP"
  print "  rules  : before=$before added=$delta total=$actual"
else
  print "OK: pruned from $PREFS"
  print "  backup : $BACKUP"
  print "  rules  : before=$before removed=$delta remaining=$actual"
fi
print "  sha256 : $(sha256sum -- "$PREFS" | awk '{print $1}')"