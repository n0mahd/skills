#!/usr/bin/env bash
# audit-host.sh — Strictly read-only, zero-dependency host compute scorecard
# for parallel-agent density (Linux & macOS).
#
# Checks:
#   (a) /tmp filesystem type (tmpfs vs disk), usage & top offenders
#   (b) Host RAM / swap / zram & Linux /proc/pressure/{memory,cpu} PSI stalls
#   (c) GUI vs headless browser process count & total RSS
#   (d) ~/.gitconfig [pack] settings (threads, windowMemory, packSizeLimit)
#   (e) BROWSER=false headless guardrail
#   (f) sccache / pnpm / bun / uv installation & cache config health
#   (g) Worktree counts (~/.t3/worktrees, ~/Projects/*/.claude/worktrees)
#       & .t3-project/{instructions,memory}.md brief sizes
#
# Read-only guarantee: creates no files, modifies no config, kills no processes.
# Privacy guarantee: prints no secrets, tokens, emails, hostnames, or usernames.

set -u

VERBOSE=0
for arg in "$@"; do
  case "$arg" in
    -v|--verbose) VERBOSE=1 ;;
    -h|--help)
      cat <<'EOF'
Usage: audit-host.sh [--verbose]

Strictly read-only compute scorecard for parallel-agent density.
  -v, --verbose   Show individual worktree/brief entries (paths relative to ~)
  -h, --help      Show this help message
EOF
      exit 0
      ;;
  esac
done

OS="$(uname -s 2>/dev/null || echo Unknown)"
ARCH="$(uname -m 2>/dev/null || echo unknown)"

OK_COUNT=0
WARN_COUNT=0
ALERT_COUNT=0

# --- Formatting helpers ---
section() {
  printf '\n== %s ==\n' "$1"
}

status_ok() {
  OK_COUNT=$((OK_COUNT + 1))
  printf '  [OK]    %s\n' "$1"
}

status_warn() {
  WARN_COUNT=$((WARN_COUNT + 1))
  printf '  [WARN]  %s\n' "$1"
}

status_alert() {
  ALERT_COUNT=$((ALERT_COUNT + 1))
  printf '  [ALERT] %s\n' "$1"
}

status_info() {
  printf '  [INFO]  %s\n' "$1"
}

# Format KiB to human-readable MiB/GiB using awk (portable, no bc needed)
fmt_kib() {
  awk -v k="${1:-0}" 'BEGIN {
    if (k >= 1048576) printf "%.1f GiB", k / 1048576;
    else if (k >= 1024) printf "%.1f MiB", k / 1024;
    else printf "%d KiB", k;
  }'
}

# Format bytes to KiB
fmt_bytes_kib() {
  awk -v b="${1:-0}" 'BEGIN { printf "%.1f KiB", b / 1024; }'
}

# Return mtime in epoch seconds (portable Linux/macOS), or 0 on error
file_mtime() {
  local p="$1"
  if [ "$OS" = "Darwin" ]; then
    stat -f '%m' "$p" 2>/dev/null || echo 0
  else
    stat -c '%Y' "$p" 2>/dev/null || echo 0
  fi
}

# Redact $HOME prefix to ~ for safe display
tilde_path() {
  local p="$1"
  if [ -n "${HOME:-}" ]; then
    printf '%s\n' "${p/#$HOME/\~}"
  else
    printf '%s\n' "$p"
  fi
}

printf 'Parallel Agent Stack — Host Compute Audit (%s %s)\n' "$OS" "$ARCH"

# =============================================================================
# (a) /tmp filesystem type (tmpfs vs disk) & usage + top offenders
# =============================================================================
section "1. /tmp Filesystem & Usage"

TMP_FSTYPE="unknown"
TMP_USED_KIB=0
TMP_TOTAL_KIB=0
TMP_PCT=0

if [ "$OS" = "Linux" ]; then
  if read -r _fs TMP_FSTYPE TMP_TOTAL_KIB TMP_USED_KIB _avail _pct _mnt < <(df -PkT /tmp 2>/dev/null | awk 'NR==2 {print $1, $2, $3, $4, $5, $6, $7}'); then
    TMP_PCT="${_pct%%%}"
  fi
elif [ "$OS" = "Darwin" ]; then
  TMP_FSTYPE="$(stat -f '%T' /tmp 2>/dev/null || echo apfs)"
  if read -r _fs TMP_TOTAL_KIB TMP_USED_KIB _avail _pct _mnt < <(df -Pk /tmp 2>/dev/null | awk 'NR==2 {print $1, $2, $3, $4, $5, $6}'); then
    TMP_PCT="${_pct%%%}"
  fi
fi

TMP_SUMMARY="fs=${TMP_FSTYPE}, used=$(fmt_kib "$TMP_USED_KIB") / $(fmt_kib "$TMP_TOTAL_KIB") (${TMP_PCT}%)"
if [ "$TMP_FSTYPE" = "tmpfs" ]; then
  if [ "$TMP_USED_KIB" -ge 1048576 ] || [ "${TMP_PCT:-0}" -ge 50 ]; then
    status_alert "/tmp is RAM-backed tmpfs and heavily used ($TMP_SUMMARY)"
  elif [ "$TMP_USED_KIB" -ge 262144 ] || [ "${TMP_PCT:-0}" -ge 20 ]; then
    status_warn "/tmp is RAM-backed tmpfs with notable usage ($TMP_SUMMARY)"
  else
    status_warn "/tmp is RAM-backed tmpfs ($TMP_SUMMARY) — heavy builds/caches in /tmp consume RAM"
  fi

  # Check disk-backed cache env vars when /tmp is tmpfs
  MISSING_TMP_ENVS=()
  [ -z "${GOTMPDIR:-}" ] && MISSING_TMP_ENVS+=("GOTMPDIR")
  [ -z "${NODE_COMPILE_CACHE:-}" ] && MISSING_TMP_ENVS+=("NODE_COMPILE_CACHE")
  [ -z "${JEST_CACHE_DIR:-}" ] && MISSING_TMP_ENVS+=("JEST_CACHE_DIR")
  if [ "${#MISSING_TMP_ENVS[@]}" -gt 0 ]; then
    status_info "Disk-backed cache overrides unset: ${MISSING_TMP_ENVS[*]} (set to ~/.cache/... to keep /tmp off RAM)"
  else
    status_ok "Disk-backed cache overrides set (GOTMPDIR, NODE_COMPILE_CACHE, JEST_CACHE_DIR)"
  fi
else
  status_ok "/tmp is disk-backed ($TMP_SUMMARY)"
fi

# Top offenders in /tmp (strictly read-only, skip unreadable entries)
TOP_TMP="$(
  shopt -s nullglob dotglob
  entries=(/tmp/*)
  if [ "${#entries[@]}" -gt 0 ]; then
    du -skx "${entries[@]}" 2>/dev/null | sort -rn | head -n 5
  fi
)"
if [ -n "$TOP_TMP" ]; then
  status_info "Top /tmp entries:"
  while IFS=$'\t' read -r kb path; do
    [ -z "${kb:-}" ] && continue
    [ "$kb" -eq 0 ] 2>/dev/null && continue
    base="$(basename "$path")"
    printf '          %10s  /tmp/%s\n' "$(fmt_kib "$kb")" "$base"
  done <<< "$TOP_TMP"
fi

# =============================================================================
# (b) Host RAM / swap / zram & Linux /proc/pressure/{memory,cpu} PSI stalls
# =============================================================================
section "2. Host RAM, Swap, Zram & PSI Pressure"

if [ "$OS" = "Linux" ] && [ -r /proc/meminfo ]; then
  MEM_TOTAL_KIB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)"
  MEM_AVAIL_KIB="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)"
  SWAP_TOTAL_KIB="$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo)"
  SWAP_FREE_KIB="$(awk '/^SwapFree:/ {print $2}' /proc/meminfo)"
  MEM_USED_KIB=$((MEM_TOTAL_KIB - MEM_AVAIL_KIB))
  SWAP_USED_KIB=$((SWAP_TOTAL_KIB - SWAP_FREE_KIB))
  MEM_USED_PCT="$(awk -v u="$MEM_USED_KIB" -v t="$MEM_TOTAL_KIB" 'BEGIN { if (t>0) printf "%d", (u*100)/t; else print 0 }')"

  MEM_LINE="RAM: used=$(fmt_kib "$MEM_USED_KIB") / $(fmt_kib "$MEM_TOTAL_KIB") (${MEM_USED_PCT}%), avail=$(fmt_kib "$MEM_AVAIL_KIB")"
  if [ "$MEM_USED_PCT" -ge 90 ]; then
    status_alert "$MEM_LINE"
  elif [ "$MEM_USED_PCT" -ge 80 ]; then
    status_warn "$MEM_LINE"
  else
    status_ok "$MEM_LINE"
  fi

  if [ "$SWAP_TOTAL_KIB" -gt 0 ]; then
    SWAP_PCT="$(awk -v u="$SWAP_USED_KIB" -v t="$SWAP_TOTAL_KIB" 'BEGIN { if (t>0) printf "%d", (u*100)/t; else print 0 }')"
    SWAP_LINE="Swap: used=$(fmt_kib "$SWAP_USED_KIB") / $(fmt_kib "$SWAP_TOTAL_KIB") (${SWAP_PCT}%)"
    if [ "$SWAP_PCT" -ge 50 ]; then
      status_warn "$SWAP_LINE"
    else
      status_ok "$SWAP_LINE"
    fi
  else
    status_info "Swap: disabled (0 B)"
  fi

  # Zram check
  if command -v zramctl >/dev/null 2>&1; then
    ZRAM_OUT="$(zramctl --noheadings --output NAME,DISKSIZE,DATA,COMPR 2>/dev/null || true)"
    if [ -n "$ZRAM_OUT" ]; then
      status_info "Zram active: $(printf '%s' "$ZRAM_OUT" | tr '\n' ';' | sed 's/;$//; s/  */ /g')"
    else
      status_info "Zram: no active devices"
    fi
  elif compgen -G "/sys/block/zram*" >/dev/null 2>&1; then
    status_info "Zram: kernel block device present (zramctl not installed)"
  else
    status_info "Zram: none detected"
  fi

  # Linux PSI stalls (/proc/pressure/memory and /proc/pressure/cpu)
  for res in memory cpu; do
    psi_file="/proc/pressure/$res"
    if [ -r "$psi_file" ]; then
      some_line="$(awk '/^some / {print $2, $3, $4}' "$psi_file")"
      full_line="$(awk '/^full / {print $2, $3, $4}' "$psi_file")"
      avg60="$(awk '/^some / {for (i=1;i<=NF;i++) if ($i ~ /^avg60=/) {sub(/^avg60=/,"",$i); print $i}}' "$psi_file")"
      psi_msg="PSI $res: some($some_line)"
      [ -n "$full_line" ] && psi_msg="$psi_msg full($full_line)"
      if awk -v v="${avg60:-0}" 'BEGIN { exit !(v >= 10.0) }'; then
        status_alert "$psi_msg"
      elif awk -v v="${avg60:-0}" 'BEGIN { exit !(v >= 1.0) }'; then
        status_warn "$psi_msg"
      else
        status_ok "$psi_msg"
      fi
    else
      status_info "PSI $res: unavailable (/proc/pressure/$res not readable)"
    fi
  done
elif [ "$OS" = "Darwin" ]; then
  MEM_BYTES="$(sysctl -n hw.memsize 2>/dev/null || echo 0)"
  MEM_TOTAL_KIB=$((MEM_BYTES / 1024))
  SWAP_LINE="$(sysctl -n vm.swapusage 2>/dev/null || echo unavailable)"
  status_info "RAM total: $(fmt_kib "$MEM_TOTAL_KIB") | Swap: $SWAP_LINE"
  status_info "PSI stalls: skipped (Linux /proc/pressure only)"
else
  status_info "RAM/PSI check unsupported on $OS"
fi

# =============================================================================
# (c) GUI vs headless Chromium/browser process count & total RSS
# =============================================================================
section "3. Browser Processes (GUI vs Headless)"

BROWSER_STATS="$(
  ps -eo pid=,rss=,args= 2>/dev/null | awk '
    BEGIN {
      gui_cnt = 0; gui_rss = 0;
      hl_cnt = 0;  hl_rss = 0;
    }
    {
      rss = $2 + 0;
      $1 = ""; $2 = "";
      cmd = tolower($0);
      # Skip this audit script and common shell/awk helpers
      if (cmd ~ /audit-host\.sh/ || cmd ~ /^[[:space:]]*(awk|grep|rg|sed|ps)[[:space:]]/) next;
      # Match Chromium/Chrome/Brave/Edge/Firefox/Playwright/WebKit browser binaries
      if (cmd ~ /(chromium|chrome|brave|msedge|firefox|webkit|playwright)/) {
        # Exclude language servers or unrelated CLI tools unless actual browser binary
        if (cmd ~ /--headless/ || cmd ~ /ozone-platform=headless/ || cmd ~ /headless_shell/) {
          hl_cnt++; hl_rss += rss;
        } else {
          gui_cnt++; gui_rss += rss;
        }
      }
    }
    END {
      printf "%d %d %d %d\n", gui_cnt, gui_rss, hl_cnt, hl_rss;
    }
  '
)"
read -r GUI_CNT GUI_RSS HL_CNT HL_RSS <<< "${BROWSER_STATS:-0 0 0 0}"
TOTAL_BROWSER_RSS=$((GUI_RSS + HL_RSS))

IS_HEADLESS_LINUX=0
if [ "$OS" = "Linux" ] && [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
  IS_HEADLESS_LINUX=1
fi

if [ "$GUI_CNT" -gt 0 ] && [ "$IS_HEADLESS_LINUX" -eq 1 ]; then
  status_warn "GUI browser processes on headless Linux: count=${GUI_CNT}, RSS=$(fmt_kib "$GUI_RSS")"
elif [ "$GUI_RSS" -ge 4194304 ]; then
  status_warn "GUI browser processes: count=${GUI_CNT}, RSS=$(fmt_kib "$GUI_RSS") (>4 GiB)"
else
  status_ok "GUI browser processes: count=${GUI_CNT}, RSS=$(fmt_kib "$GUI_RSS")"
fi

if [ "$HL_RSS" -ge 2097152 ]; then
  status_warn "Headless browser processes: count=${HL_CNT}, RSS=$(fmt_kib "$HL_RSS") (>2 GiB — check for leaked renderers)"
else
  status_ok "Headless browser processes: count=${HL_CNT}, RSS=$(fmt_kib "$HL_RSS")"
fi
status_info "Combined browser RSS: $(fmt_kib "$TOTAL_BROWSER_RSS")"

# =============================================================================
# (d) ~/.gitconfig [pack] settings
# =============================================================================
section "4. Git [pack] Limits (~/.gitconfig)"

if command -v git >/dev/null 2>&1; then
  PACK_THREADS="$(git config --global --get pack.threads 2>/dev/null || true)"
  PACK_WINMEM="$(git config --global --get pack.windowMemory 2>/dev/null || true)"
  PACK_LIMIT="$(git config --global --get pack.packSizeLimit 2>/dev/null || true)"
  GC_DETACH="$(git config --global --get gc.autoDetach 2>/dev/null || true)"

  MISSING_PACK=()
  [ -z "$PACK_THREADS" ] && MISSING_PACK+=("pack.threads")
  [ -z "$PACK_WINMEM" ] && MISSING_PACK+=("pack.windowMemory")
  [ -z "$PACK_LIMIT" ] && MISSING_PACK+=("pack.packSizeLimit")

  if [ "${#MISSING_PACK[@]}" -eq 0 ]; then
    status_ok "pack.threads=${PACK_THREADS}, pack.windowMemory=${PACK_WINMEM}, pack.packSizeLimit=${PACK_LIMIT} (gc.autoDetach=${GC_DETACH:-default})"
  else
    status_warn "Uncapped git pack settings (${MISSING_PACK[*]} unset) — pack-objects can spike all cores & multi-GB RAM"
    status_info "Current: threads=${PACK_THREADS:-unset}, windowMemory=${PACK_WINMEM:-unset}, packSizeLimit=${PACK_LIMIT:-unset}"
  fi
else
  status_info "git not found in PATH"
fi

# =============================================================================
# (e) BROWSER=false headless guardrail
# =============================================================================
section "5. Headless BROWSER Guardrail"

BROWSER_VAL="${BROWSER:-}"
if [ "$IS_HEADLESS_LINUX" -eq 1 ]; then
  if [ "$BROWSER_VAL" = "false" ]; then
    status_ok "BROWSER=false is set on headless Linux (blocks CLI OAuth GUI browser leaks)"
  elif [ -z "$BROWSER_VAL" ]; then
    status_warn "BROWSER is unset on headless Linux (no DISPLAY/WAYLAND_DISPLAY) — set 'export BROWSER=false'"
  else
    status_warn "BROWSER is set (not 'false') on headless Linux — recommend 'export BROWSER=false'"
  fi
else
  if [ "$BROWSER_VAL" = "false" ]; then
    status_ok "BROWSER=false is set"
  elif [ -z "$BROWSER_VAL" ]; then
    status_ok "GUI/desktop environment detected (BROWSER unset)"
  else
    status_ok "GUI/desktop environment detected (BROWSER configured)"
  fi
fi

# =============================================================================
# (f) sccache / pnpm / bun / uv cache config health & installed status
# =============================================================================
section "6. Global Hardlink / CoW Cache Tools"

# sccache
if command -v sccache >/dev/null 2>&1; then
  CARGO_CFG=""
  [ -f "${HOME:-}/.cargo/config.toml" ] && CARGO_CFG="${HOME}/.cargo/config.toml"
  [ -z "$CARGO_CFG" ] && [ -f "${HOME:-}/.cargo/config" ] && CARGO_CFG="${HOME}/.cargo/config"
  if [ -n "$CARGO_CFG" ] && grep -Eq 'rustc-wrapper.*sccache' "$CARGO_CFG" 2>/dev/null; then
    status_ok "sccache: installed & wired in $(tilde_path "$CARGO_CFG") (SCCACHE_CACHE_SIZE=${SCCACHE_CACHE_SIZE:-default})"
  else
    status_warn "sccache: installed but not configured as rustc-wrapper in ~/.cargo/config.toml"
  fi
else
  status_info "sccache: not installed (recommended if building Rust across parallel worktrees)"
fi

# pnpm
if command -v pnpm >/dev/null 2>&1; then
  PNPM_METHOD=""
  for f in "${HOME:-}/.config/pnpm/rc" "${HOME:-}/.npmrc"; do
    if [ -f "$f" ]; then
      m="$(grep -E '^[[:space:]]*package-import-method[[:space:]]*=' "$f" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '[:space:]')"
      [ -n "$m" ] && PNPM_METHOD="$m"
    fi
  done
  if [ -n "$PNPM_METHOD" ]; then
    status_ok "pnpm: installed (package-import-method=${PNPM_METHOD})"
  else
    status_warn "pnpm: installed (package-import-method unset; defaults to auto, pin 'auto' in ~/.config/pnpm/rc)"
  fi
else
  status_info "pnpm: not installed"
fi

# bun
if command -v bun >/dev/null 2>&1; then
  BUN_BACKEND=""
  if [ -f "${HOME:-}/.bunfig.toml" ]; then
    BUN_BACKEND="$(grep -E '^[[:space:]]*backend[[:space:]]*=' "${HOME}/.bunfig.toml" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'"'"'')"
  fi
  if [ -n "$BUN_BACKEND" ]; then
    status_ok "bun: installed (install.backend=${BUN_BACKEND})"
  elif [ "$OS" = "Darwin" ]; then
    status_ok "bun: installed (macOS APFS defaults to clonefile)"
  else
    status_warn "bun: installed (~/.bunfig.toml install.backend unset — set backend = \"hardlink\" on Linux)"
  fi
else
  status_info "bun: not installed"
fi

# uv
if command -v uv >/dev/null 2>&1; then
  UV_MODE="${UV_LINK_MODE:-}"
  if [ -z "$UV_MODE" ] && [ -f "${HOME:-}/.config/uv/uv.toml" ]; then
    UV_MODE="$(grep -E '^[[:space:]]*link-mode[[:space:]]*=' "${HOME}/.config/uv/uv.toml" 2>/dev/null | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'"'"'')"
  fi
  if [ -n "$UV_MODE" ]; then
    status_ok "uv: installed (link-mode=${UV_MODE})"
  else
    status_warn "uv: installed (link-mode unset — set 'clone' on CoW FS or 'hardlink' on ext4 in ~/.config/uv/uv.toml)"
  fi
else
  status_info "uv: not installed"
fi

# =============================================================================
# (g) Stale worktrees & oversized .t3-project/{instructions,memory}.md briefs
# =============================================================================
section "7. Worktree & Coordinator Brief Hygiene"

NOW_EPOCH="$(date +%s)"
STALE_24H_SEC=86400
STALE_7D_SEC=604800

# Helper: classify worktree age using .git/HEAD or dir mtime (never .git/index)
worktree_age_sec() {
  local wt="$1"
  local m=0
  if [ -f "$wt/.git" ]; then
    local gitdir
    gitdir="$(sed -n 's/^gitdir:[[:space:]]*//p' "$wt/.git" 2>/dev/null | head -n 1)"
    if [ -n "$gitdir" ]; then
      # Resolve relative gitdir if needed
      case "$gitdir" in
        /*) ;;
        *) gitdir="$wt/$gitdir" ;;
      esac
      if [ -f "$gitdir/logs/HEAD" ]; then
        m="$(file_mtime "$gitdir/logs/HEAD")"
      elif [ -f "$gitdir/HEAD" ]; then
        m="$(file_mtime "$gitdir/HEAD")"
      fi
    fi
  fi
  if [ "$m" -eq 0 ]; then
    m="$(file_mtime "$wt")"
  fi
  if [ "$m" -gt 0 ] && [ "$NOW_EPOCH" -ge "$m" ]; then
    echo $((NOW_EPOCH - m))
  else
    echo 0
  fi
}

# 7a. ~/.t3/worktrees/<project>/<worktree>
T3_WT_ROOT="${HOME:-}/.t3/worktrees"
T3_TOTAL=0
T3_IDLE_24H=0
T3_STALE_7D=0
if [ -d "$T3_WT_ROOT" ]; then
  shopt -s nullglob
  for proj_dir in "$T3_WT_ROOT"/*; do
    [ -d "$proj_dir" ] || continue
    for wt_dir in "$proj_dir"/*; do
      [ -d "$wt_dir" ] || continue
      T3_TOTAL=$((T3_TOTAL + 1))
      age="$(worktree_age_sec "$wt_dir")"
      [ "$age" -ge "$STALE_24H_SEC" ] && T3_IDLE_24H=$((T3_IDLE_24H + 1))
      [ "$age" -ge "$STALE_7D_SEC" ] && T3_STALE_7D=$((T3_STALE_7D + 1))
    done
  done
  if [ "$T3_STALE_7D" -gt 0 ]; then
    status_warn "~/.t3/worktrees: total=${T3_TOTAL}, idle>24h=${T3_IDLE_24H}, stale>7d=${T3_STALE_7D}"
  else
    status_ok "~/.t3/worktrees: total=${T3_TOTAL}, idle>24h=${T3_IDLE_24H}, stale>7d=${T3_STALE_7D}"
  fi
else
  status_info "~/.t3/worktrees: not present"
fi

# 7b. ~/Projects/*/.claude/worktrees/*
PROJECTS_ROOT="${HOME:-}/Projects"
CLAUDE_REPOS=0
CLAUDE_TOTAL=0
CLAUDE_IDLE_24H=0
CLAUDE_STALE_7D=0
if [ -d "$PROJECTS_ROOT" ]; then
  shopt -s nullglob
  for repo_dir in "$PROJECTS_ROOT"/*; do
    wt_parent="$repo_dir/.claude/worktrees"
    [ -d "$wt_parent" ] || continue
    repo_has_wt=0
    for wt_dir in "$wt_parent"/*; do
      [ -d "$wt_dir" ] || continue
      repo_has_wt=1
      CLAUDE_TOTAL=$((CLAUDE_TOTAL + 1))
      age="$(worktree_age_sec "$wt_dir")"
      [ "$age" -ge "$STALE_24H_SEC" ] && CLAUDE_IDLE_24H=$((CLAUDE_IDLE_24H + 1))
      [ "$age" -ge "$STALE_7D_SEC" ] && CLAUDE_STALE_7D=$((CLAUDE_STALE_7D + 1))
    done
    [ "$repo_has_wt" -eq 1 ] && CLAUDE_REPOS=$((CLAUDE_REPOS + 1))
  done
  if [ "$CLAUDE_STALE_7D" -gt 0 ]; then
    status_warn "~/Projects/*/.claude/worktrees: repos=${CLAUDE_REPOS}, total=${CLAUDE_TOTAL}, idle>24h=${CLAUDE_IDLE_24H}, stale>7d=${CLAUDE_STALE_7D}"
  elif [ "$CLAUDE_TOTAL" -gt 0 ]; then
    status_ok "~/Projects/*/.claude/worktrees: repos=${CLAUDE_REPOS}, total=${CLAUDE_TOTAL}, idle>24h=${CLAUDE_IDLE_24H}, stale>7d=${CLAUDE_STALE_7D}"
  else
    status_ok "~/Projects/*/.claude/worktrees: none found"
  fi
else
  status_info "~/Projects: not present"
fi

# 7c. Oversized .t3-project/{instructions,memory}.md briefs (>10 KiB warn, >16 KiB bloat)
BRIEF_WARN_BYTES=10240
BRIEF_BLOAT_BYTES=16384
BRIEF_CHECKED=0
BRIEF_OK=0
BRIEF_WARN=0
BRIEF_BLOAT=0
BRIEF_MAX_BYTES=0
VERBOSE_BRIEFS=()

check_brief_file() {
  local f="$1"
  [ -f "$f" ] || return 0
  local sz
  sz="$(wc -c < "$f" 2>/dev/null | tr -d '[:space:]')"
  sz="${sz:-0}"
  BRIEF_CHECKED=$((BRIEF_CHECKED + 1))
  [ "$sz" -gt "$BRIEF_MAX_BYTES" ] && BRIEF_MAX_BYTES="$sz"
  if [ "$sz" -gt "$BRIEF_BLOAT_BYTES" ]; then
    BRIEF_BLOAT=$((BRIEF_BLOAT + 1))
    VERBOSE_BRIEFS+=("BLOAT $(fmt_bytes_kib "$sz")  $(tilde_path "$f")")
  elif [ "$sz" -gt "$BRIEF_WARN_BYTES" ]; then
    BRIEF_WARN=$((BRIEF_WARN + 1))
    VERBOSE_BRIEFS+=("WARN  $(fmt_bytes_kib "$sz")  $(tilde_path "$f")")
  else
    BRIEF_OK=$((BRIEF_OK + 1))
  fi
}

# Check current working directory if it has .t3-project/
if [ -d ".t3-project" ]; then
  check_brief_file ".t3-project/instructions.md"
  check_brief_file ".t3-project/memory.md"
fi

# Check repos under ~/Projects/*/.t3-project/
if [ -d "$PROJECTS_ROOT" ]; then
  shopt -s nullglob
  for repo_dir in "$PROJECTS_ROOT"/*; do
    [ -d "$repo_dir/.t3-project" ] || continue
    # Avoid double-counting if PWD is this repo
    if [ "$(cd "$repo_dir" 2>/dev/null && pwd -P)" = "$(pwd -P)" ]; then
      continue
    fi
    check_brief_file "$repo_dir/.t3-project/instructions.md"
    check_brief_file "$repo_dir/.t3-project/memory.md"
  done
fi

if [ "$BRIEF_CHECKED" -eq 0 ]; then
  status_info ".t3-project/{instructions,memory}.md: none found"
elif [ "$BRIEF_BLOAT" -gt 0 ]; then
  status_alert ".t3-project briefs: checked=${BRIEF_CHECKED}, ok=${BRIEF_OK}, warn(>10KiB)=${BRIEF_WARN}, bloat(>16KiB)=${BRIEF_BLOAT}, max=$(fmt_bytes_kib "$BRIEF_MAX_BYTES")"
elif [ "$BRIEF_WARN" -gt 0 ]; then
  status_warn ".t3-project briefs: checked=${BRIEF_CHECKED}, ok=${BRIEF_OK}, warn(>10KiB)=${BRIEF_WARN}, bloat(>16KiB)=${BRIEF_BLOAT}, max=$(fmt_bytes_kib "$BRIEF_MAX_BYTES")"
else
  status_ok ".t3-project briefs: checked=${BRIEF_CHECKED}, all <=10 KiB (max=$(fmt_bytes_kib "$BRIEF_MAX_BYTES"))"
fi

if [ "$VERBOSE" -eq 1 ] && [ "${#VERBOSE_BRIEFS[@]}" -gt 0 ]; then
  for line in "${VERBOSE_BRIEFS[@]}"; do
    printf '          %s\n' "$line"
  done
fi

# =============================================================================
# Summary Scorecard
# =============================================================================
printf '\nScorecard: %d ok · %d warn · %d alert\n' "$OK_COUNT" "$WARN_COUNT" "$ALERT_COUNT"
exit 0
