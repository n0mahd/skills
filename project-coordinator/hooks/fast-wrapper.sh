#!/bin/sh
# Ultra-fast (~2-7ms) POSIX sh pre-filter before launching Python.
# Usage:
#   fast-wrapper.sh <guard-script.py>           (legacy per-script mode)
#   fast-wrapper.sh <event-name>                (single-entrypoint event mode)
#   MIXTAPE_HOOK_EVENT=<event> fast-wrapper.sh  (hook-manager env mode)
# Immediately exits (0ms Python startup) for Antigravity inner PreInvocation calls,
# git worktrees (/.t3/worktrees/*), and repos without `.t3-project/`.
TARGET="${MIXTAPE_HOOK_EVENT:-${1:-}}"
if [ -z "$TARGET" ]; then
  exit 0
fi

case "$TARGET" in
  session-start|SessionStart) GUARD="drift-guard.py" ;;
  user-prompt|UserPromptSubmit|BeforeAgent|PreInvocation) GUARD="cadence-refresh.py" ;;
  pre-tool-use|PreToolUse) GUARD="stay-clean.py" ;;
  stop|Stop) GUARD="task-sync.py" ;;
  *.py) GUARD="$TARGET" ;;
  *) exit 0 ;;
esac

INPUT=$(cat)

fast_exit() {
  case "$INPUT" in
    *hookEventName*|*conversationId*|*toolCall*|*terminationReason*|*invocationNum*)
      printf '{}\n'
      ;;
  esac
  exit 0
}

# Pure-sh fast-exit for Antigravity PreInvocation inner tool calls (invocationNum != 0).
if [ "$GUARD" = "cadence-refresh.py" ]; then
  case "$INPUT" in
    *'"invocationNum"'*)
      INV_NUM=$(printf '%s' "$INPUT" | sed -n 's/.*"invocationNum"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' | head -n 1)
      if [ -n "$INV_NUM" ] && [ "$INV_NUM" != "0" ]; then
        fast_exit
      fi
      ;;
  esac
fi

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
