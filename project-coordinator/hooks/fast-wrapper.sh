#!/bin/sh
# Ultra-fast (~7ms) POSIX sh pre-filter before launching Python.
# Usage: fast-wrapper.sh <guard-script.py>
# Immediately exits (0ms Python startup) for git worktrees and repos without `.t3-project/`.
GUARD="${1:-}"
if [ -z "$GUARD" ]; then
  exit 0
fi

INPUT=$(cat)

fast_exit() {
  case "$INPUT" in
    *hookEventName*|*conversationId*|*toolCall*|*terminationReason*|*invocationNum*)
      printf '{}\n'
      ;;
  esac
  exit 0
}

DIR_CAND=$(printf '%s' "$INPUT" | sed -n 's/.*"cwd"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
if [ -z "$DIR_CAND" ]; then
  DIR_CAND=$(printf '%s' "$INPUT" | sed -n 's/.*"workspacePaths"[[:space:]]*:[[:space:]]*\[[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
fi

if [ -n "$DIR_CAND" ] && [ -d "$DIR_CAND" ]; then
  case "$DIR_CAND" in
    */.t3/worktrees/*) fast_exit ;;
  esac
  CUR="$DIR_CAND"
  FOUND=0
  while :; do
    if [ -d "$CUR/.t3-project" ]; then
      FOUND=1
      break
    fi
    if [ -e "$CUR/.git" ] || [ "$CUR" = "/" ] || [ "$CUR" = "." ]; then
      break
    fi
    CUR=$(dirname "$CUR")
  done
  if [ "$FOUND" -eq 0 ]; then
    fast_exit
  fi
fi

HOOK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
printf '%s' "$INPUT" | exec python3 "$HOOK_DIR/$GUARD"
