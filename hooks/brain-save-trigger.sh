#!/bin/bash
# brain-save-trigger.sh — proactive brain-save trigger
# Modes: stop (threshold check) | precompact (last-chance blocker) | prompt-check (inject reminder)
#
# Stop-mode logic (decision: decisions/stop-hook-smart-trigger.md):
#   - Thresholds fire at ascending % of absolute context usage (lowest=soft, top=last-chance)
#   - Delta-guard: skip if (PCT - last_save_pct) < DELTA_GUARD, except at top threshold (always fires)
#   - SAVE_LATER marker lets the user skip ONE trigger in the soft zone (lowest threshold only)
#   - Zone-based messaging (soft / serious / last-chance)
#
# Defaults (2026-05) calibrated for 1M-context reality: sessions live in 0-50%,
# degradation ~40%, manual /compact ~43%. Override via env in settings.json.
IFS=',' read -ra THRESHOLDS <<< "${SYMBIOSIS_BRAIN_SAVE_THRESHOLDS:-25,35,45}"
DELTA_GUARD="${SYMBIOSIS_BRAIN_SAVE_DELTA_GUARD:-10}"

# Interpreter for the stdlib-only (json/sys) one-liners below. They never import
# symbiosis_brain, so they need no uv and no project venv - only a Python 3 on PATH.
# `python` first keeps Windows byte-identical (it is on PATH there); `python3` covers
# Linux, where PEP 394 guarantees only the versioned name - the root cause of
# HITS/ROUTE_HINTS/SUPERSEDE_FIRED silently coming back empty on Ubuntu. The last
# branch preserves today's fail-open behaviour when neither name resolves.
if command -v python >/dev/null 2>&1; then
  PY_BIN=python
elif command -v python3 >/dev/null 2>&1; then
  PY_BIN=python3
else
  PY_BIN=python
fi

MODE="${1:-stop}"
INPUT=$(cat)

SESSION_ID=$(echo "$INPUT" | grep -oE '"session_id": *"[^"]*"' | head -1 | sed -E 's/.*: *"//;s/"$//')
[ -z "$SESSION_ID" ] && SESSION_ID="default"
SB_TMP="${TMPDIR:-${TEMP:-/tmp}}"

SB_DIR=${BASH_SOURCE[0]}
case $SB_DIR in *[/\\]*) SB_DIR=${SB_DIR%[/\\]*} ;; *) SB_DIR=. ;; esac
. "$SB_DIR/sb-hooklib.sh" 2>/dev/null || exit 0

TRIGGERED_FILE="$SB_TMP/brain-triggered-${SESSION_ID}"

if [ "$MODE" = "stop" ]; then
  # Prevent infinite loop in blocking mode
  echo "$INPUT" | grep -q '"stop_hook_active":true' && exit 0

  # Read context percentage from statusline export (per-session, updated every 10s)
  sb_context_read "$SESSION_ID"
  PCT=$SB_CONTEXT_PCT
  [ -z "$PCT" ] && exit 0

  # Read last-save marker (written by skill brain-save after successful brain_write)
  LAST_SAVE_PCT=$(cat "$SB_TMP/brain-last-save-pct-${SESSION_ID}" 2>/dev/null)
  [ -z "$LAST_SAVE_PCT" ] && LAST_SAVE_PCT=0
  DELTA=$((PCT - LAST_SAVE_PCT))

  SAVE_LATER_FILE="$SB_TMP/brain-save-later-${SESSION_ID}"

  # Zone boundaries derived from the (ascending) threshold list: lowest = soft,
  # top = last-chance, anything between = serious.
  SOFT="${THRESHOLDS[0]}"
  TOP="${THRESHOLDS[${#THRESHOLDS[@]}-1]}"

  # Find HIGHEST uncrossed threshold that PCT has crossed (iterate in reverse).
  # Rationale: when PCT jumps past multiple thresholds, we want the message to
  # reflect the current zone, not the lowest threshold. Example: with 25/35/45,
  # PCT=46 fires the top zone ("last-chance"), not the soft zone.
  for (( i=${#THRESHOLDS[@]}-1; i>=0; i-- )); do
    T="${THRESHOLDS[$i]}"
    if [ "$PCT" -ge "$T" ] 2>/dev/null; then
      if ! grep -q "^${T}$" "$TRIGGERED_FILE" 2>/dev/null; then
        # Delta-guard: skip if recently saved (except at the top threshold, which is critical)
        if [ "$T" -lt "$TOP" ] && [ "$DELTA" -lt "$DELTA_GUARD" ] 2>/dev/null; then
          exit 0
        fi

        # SAVE_LATER: one-shot skip, soft zone only (lowest threshold)
        if [ "$T" -eq "$SOFT" ] && [ "$T" -lt "$TOP" ] && [ -f "$SAVE_LATER_FILE" ]; then
          rm -f "$SAVE_LATER_FILE"
          exit 0
        fi

        # Mark all passed thresholds as triggered (so lower zones don't re-fire)
        for MARK in "${THRESHOLDS[@]}"; do
          if [ "$MARK" -le "$PCT" ] 2>/dev/null && ! grep -q "^${MARK}$" "$TRIGGERED_FILE" 2>/dev/null; then
            echo "$MARK" >> "$TRIGGERED_FILE"
          fi
        done

        # Zone-based message
        if [ "$T" -eq "$TOP" ]; then
          echo "🧠 Контекст ${PCT}% — последний шанс сохранить перед /compact." >&2
        elif [ "$T" -eq "$SOFT" ]; then
          echo "🧠 Контекст ${PCT}%, delta +${DELTA}%. Сохрани если есть что — или скажи SAVE_LATER чтобы пропустить раз." >&2
        else
          echo "🧠 Контекст ${PCT}% — пора сохранять знание, скоро /compact." >&2
        fi
        exit 2
      fi
    fi
  done
  exit 0
fi  # end of stop mode

if [ "$MODE" = "precompact" ]; then
  PRECOMPACT_FILE="$SB_TMP/brain-precompact-${SESSION_ID}"
  if [ ! -f "$PRECOMPACT_FILE" ]; then
    touch "$PRECOMPACT_FILE"
    touch "$SB_TMP/brain-precompact-pending-${SESSION_ID}"
    echo "🧠 Save memory? Type any message to trigger brain-save. Just /compact again to skip." >&2
    exit 2
  fi
  exit 0
fi

if [ "$MODE" = "prompt-check" ]; then
  # Prompt parsing, length and recall/routing gates run in search-gist once.
  # Scope for the recall below. It cannot come from SYMBIOSIS_BRAIN_SCOPE alone:
  # SessionStart writes that into CLAUDE_ENV_FILE, which Claude Code sources before
  # Bash TOOL commands only — never before a hook — so the variable is empty here and
  # the old `:-global` fallback silently searched global-only, hiding every project
  # note behind a hard SQL filter. sb_resolve_scope walks the ladder instead:
  # cwd marker -> per-session bridge file -> env -> unresolved.
  # Sourced HERE, not at the top of the file: the stop and precompact modes must keep
  # working even when this library is missing or unreadable.
  SB_DIR=${BASH_SOURCE[0]}
  # Both separators: bash invoked with a Windows-style path leaves no '/' to cut on,
  # and the library then silently fails to load.
  case $SB_DIR in *[/\\]*) SB_DIR=${SB_DIR%[/\\]*} ;; *) SB_DIR=. ;; esac
  . "$SB_DIR/sb-hooklib.sh" 2>/dev/null || true
  if declare -F sb_resolve_scope >/dev/null 2>&1; then
    sb_resolve_scope "$INPUT" "$SESSION_ID"
    SCOPE="$SB_SCOPE"; SCOPE_SRC="$SB_SCOPE_SRC"
  else
    SCOPE="${SYMBIOSIS_BRAIN_SCOPE:-}"; SCOPE_SRC=env
  fi
  # An unresolved scope searches EVERY scope (the flag is omitted below) instead of
  # pretending to be global. The header says so, and the debug log keeps one line.
  SCOPE_LABEL="${SCOPE:-all*}"
  SCOPE_ARG=()
  [ -n "$SCOPE" ] && SCOPE_ARG=(--scope "$SCOPE")

  # ── Monotonic turn-counter (C5 §6.2) — UNCONDITIONAL, increment-only ──
  # Written EVERY prompt-check turn, outside SKIP_RECALL / RULES_ENABLED /
  # search-gist gates. Distinct from brain-rules-turn-counter (which resets on
  # rules-fire at :225 and is rm'd by SessionStart). This one MUST survive
  # compact (SessionStart runs on compact but EXCLUDES this file from its
  # rm-block — see brain-session-start.sh:71-79). Read by C5 event-log and
  # PreToolUse Tier-1. Plain (non-json) suffix; orphan-GC by mtime only.
  ROUTE_TURN_FILE="$SB_TMP/brain-route-turn-${SESSION_ID}"
  ROUTE_TURN=$(cat "$ROUTE_TURN_FILE" 2>/dev/null || echo 0)
  case "$ROUTE_TURN" in ''|*[!0-9]*) ROUTE_TURN=0 ;; esac
  ROUTE_TURN=$((ROUTE_TURN + 1))
  echo "$ROUTE_TURN" > "$ROUTE_TURN_FILE"
  export SYMBIOSIS_BRAIN_ROUTE_TURN="$ROUTE_TURN"

  # Pending compact relay (existing behaviour)
  PENDING_BLOCK=""
  PENDING="$SB_TMP/brain-precompact-pending-${SESSION_ID}"
  if [ -f "$PENDING" ]; then
    rm -f "$PENDING"
    PENDING_BLOCK="🧠 Compaction was blocked. Run brain-save to preserve knowledge, then tell user to repeat /compact."
  fi

  # ── Defaults / config ───────────────────────────────────
  RECALL_ENABLED="${SYMBIOSIS_BRAIN_RECALL_ENABLED:-true}"
  RECALL_TOP_K="${SYMBIOSIS_BRAIN_RECALL_TOP_K:-5}"
  RECALL_SKIP_SHORT_CHARS="${SYMBIOSIS_BRAIN_RECALL_SKIP_SHORT_CHARS:-15}"

  RULES_ENABLED="${SYMBIOSIS_BRAIN_RULES_ENABLED:-true}"
  RULES_ZONES="${SYMBIOSIS_BRAIN_RULES_ZONES:-30,60,85}"
  RULES_TURN_INTERVAL="${SYMBIOSIS_BRAIN_RULES_TURN_INTERVAL:-10}"
  RULES_TEXT="${SYMBIOSIS_BRAIN_RULES_TEXT:-Перед grep по коду — проверь \`.claude/docs/catalog/\` (если есть) и brain_search.
Доступно: brain_search/brain_read/brain_lint (память+гигиена), Serena (find_symbol/find_referencing_symbols), субагенты (Explore/general-purpose).
Делегируй, если сырой вывод засорит контекст или нужен независимый взгляд; не делегируй, если координация дороже самой работы.}"

  # ── C7 decompose split (§5.3). Two independently-overridable env vars. ──
  RULES_DISCIPLINE_TEXT="${SYMBIOSIS_BRAIN_RULES_DISCIPLINE_TEXT:-Доступно: brain_search/brain_read/brain_lint (память+гигиена), субагенты (Explore/general-purpose).
Делегируй, если сырой вывод засорит контекст или нужен независимый взгляд; не делегируй, если координация дороже самой работы.}"
  RULES_TOOLS_TEXT="${SYMBIOSIS_BRAIN_RULES_TOOLS_TEXT:-Перед grep по коду — проверь \`.claude/docs/catalog/\` (если есть) и brain_search.
Именованный символ: Serena (find_symbol/find_referencing_symbols) до правки.}"

  ROUTING_MODE="${SYMBIOSIS_BRAIN_ROUTING_MODE:-decompose}"
  # If the user pinned a custom unified RULES_TEXT, decompose can't faithfully
  # split it → fall back to additive (verbatim original). §8 / AC#4.
  if [ -n "${SYMBIOSIS_BRAIN_RULES_TEXT:-}" ]; then ROUTING_MODE="additive"; fi

  VAULT="${SYMBIOSIS_BRAIN_VAULT:-}"

  # ── A1: memory recall ───────────────────────────────────
  MEMORY_BLOCK=""
  ROUTE_BLOCK=""
  SUPERSEDE_FIRED=0

  if [ -n "$VAULT" ]; then
    DEBUG_LOG="${SYMBIOSIS_BRAIN_DEBUG_LOG:-$SB_TMP/brain-hook-debug.log}"
    sb_python_command
    # Preserve the old system-Python fallback when no tools checkout is known.
    SB_TIMEOUT=30
    if [ "${#SB_PY_CMD[@]}" -eq 0 ]; then
      SB_PY_CMD=("$PY_BIN")
      SB_TIMEOUT=12
    fi
    SB_T0=${EPOCHREALTIME/[.,]/}
    [ -n "$SB_T0" ] || SB_T0="$(date +%s)000000"
    CROSS_ARG=()
    if [ "${SYMBIOSIS_BRAIN_CROSS_PROJECT:-}" != 0 ] && [ "$SCOPE_SRC" = cwd ] && [ -n "$SCOPE" ] && [ "$SCOPE" != global ]; then
      CROSS_ARG=(--cross-project-budget "$SB_TIMEOUT")
    fi
    BLOCKS=$(
      printf '%s' "$INPUT" | timeout "$SB_TIMEOUT" "${SB_PY_CMD[@]}" -m symbiosis_brain search-gist \
        --vault "$VAULT" --prompt-from-stdin --hook-blocks "${SCOPE_ARG[@]}" \
        --limit "$RECALL_TOP_K" --session-id "$SESSION_ID" \
        --routing-mode "$ROUTING_MODE" --monotonic-turn "$ROUTE_TURN" \
        --hook-started-at "$SB_T0" "${CROSS_ARG[@]}" 2>>"$DEBUG_LOG"
      STATUS=$?
      if [ "${#CROSS_ARG[@]}" -ne 0 ]; then printf '\036'; fi
      exit "$STATUS"
    )
    EXIT=$?
    EXTERNAL_BLOCK=""
    if [ "${#CROSS_ARG[@]}" -ne 0 ]; then
      BLOCKS=${BLOCKS%$'\036'}
      MARKER=$'\nB:cross-project-baseline\n'
      if [[ "$BLOCKS" != *"$MARKER"* ]]; then MARKER=$'\nB:cross-project-baseline\r\n'; fi
      if [[ "$BLOCKS" == *"$MARKER"* ]]; then
        BASE_FRAME=${BLOCKS%%"$MARKER"*}
        TAIL_FRAME=${BLOCKS#*"$MARKER"}
        FRAME_OK=1; FRAME_FIRST=1
        while IFS= read -r FRAME_LINE; do
          FRAME_LINE=${FRAME_LINE%$'\r'}
          if [ "$FRAME_FIRST" = 1 ]; then
            case "$FRAME_LINE" in S0|S1) ;; *) FRAME_OK=0 ;; esac
            FRAME_FIRST=0
          else
            case "$FRAME_LINE" in M*|R*) ;; *) FRAME_OK=0 ;; esac
          fi
        done <<< "$BASE_FRAME"
        if [ "$FRAME_OK" = 1 ]; then
          TAIL_FRAME=${TAIL_FRAME//$'\r'/}
          if [ "$EXIT" = 0 ] && [[ "$TAIL_FRAME" == $'X[external memory — verify before use]\n'*$'\nZ:cross-project-complete\n' ]]; then
            TAIL_FRAME=${TAIL_FRAME%$'\nZ:cross-project-complete\n'}
            while IFS= read -r FRAME_LINE; do
              case "$FRAME_LINE" in X*) EXTERNAL_BLOCK+="${FRAME_LINE#X}"$'\n' ;; *) EXTERNAL_BLOCK=""; break ;; esac
            done <<< "$TAIL_FRAME"
            EXTERNAL_BLOCK=${EXTERNAL_BLOCK%$'\n'}
          fi
          BLOCKS=$BASE_FRAME; EXIT=0
        fi
      fi
      while [[ "$BLOCKS" == *$'\n' ]]; do BLOCKS=${BLOCKS%$'\n'}; done
    fi
    HITS=""; ROUTE_HINTS=""
    if [ "$EXIT" -ne 0 ] || [ -z "$BLOCKS" ]; then
      printf '[%s] search-gist EXIT=%s VAULT=%s SCOPE=%s SRC=%s\n' \
        "$(date -Iseconds 2>/dev/null || date)" "$EXIT" "$VAULT" "${SCOPE:-<unresolved>}" "$SCOPE_SRC" >> "$DEBUG_LOG"
    else
      # Each line is tagged data. read -r and parameter expansion never eval it.
      while IFS= read -r LINE; do
        case "$LINE" in
          S1|$'S1\r') SUPERSEDE_FIRED=1 ;;
          M*) HITS="${HITS}${LINE#M}
" ;;
          R*) ROUTE_HINTS="${ROUTE_HINTS}${LINE#R}
" ;;
        esac
      done <<< "$BLOCKS"
      HITS="${HITS%$'\n'}"; ROUTE_HINTS="${ROUTE_HINTS%$'\n'}"
      # Match command-substitution trimming of the old Python extractors on MSYS.
      HITS="${HITS%$'\r'}"; ROUTE_HINTS="${ROUTE_HINTS%$'\r'}"
    fi
    if [ -n "$HITS" ]; then
      HIT_COUNT=$(echo "$HITS" | grep -c '^- ')
      MEMORY_BLOCK="[memory: ${HIT_COUNT} hits, scope=${SCOPE_LABEL}]
$HITS"
    fi
    if [ -n "$ROUTE_HINTS" ]; then
      ROUTE_BLOCK="[route]
$(printf '%s\n' "$ROUTE_HINTS" | sed 's/^/- /')"
    fi
  fi

  # ── A2: rules ───────────────────────────────────────────
  RULES_BLOCK=""
  if [ "$RULES_ENABLED" = "true" ]; then
    sb_context_read "$SESSION_ID"
    PCT=${SB_CONTEXT_PCT:-unknown}
    SHOWN_FILE="$SB_TMP/brain-rules-shown-${SESSION_ID}"
    TURN_FILE="$SB_TMP/brain-rules-turn-counter-${SESSION_ID}"
    TURNS=$(cat "$TURN_FILE" 2>/dev/null || echo 0)
    [ -z "$TURNS" ] && TURNS=0
    TURNS=$((TURNS + 1))

    # First-turn injection: if shown file doesn't exist and we're at turn 1,
    # emit the roster once with sentinel "0" written.
    FIRST_TURN_INJECT=0
    if [ ! -f "$SHOWN_FILE" ] && [ "$TURNS" -le 1 ]; then
      FIRST_TURN_INJECT=1
      echo "0" > "$SHOWN_FILE"
    fi

    ZONE_HIT=0
    HIGHEST_CROSSED=-1
    HIGHEST_SHOWN=-1
    for Z in $(echo "$RULES_ZONES" | tr ',' ' '); do
      if [ "$PCT" -ge "$Z" ] 2>/dev/null; then
        [ "$Z" -gt "$HIGHEST_CROSSED" ] 2>/dev/null && HIGHEST_CROSSED=$Z
        if grep -q "^${Z}$" "$SHOWN_FILE" 2>/dev/null; then
          [ "$Z" -gt "$HIGHEST_SHOWN" ] 2>/dev/null && HIGHEST_SHOWN=$Z
        fi
      fi
    done
    # Trigger only if the highest crossed zone hasn't been shown yet
    if [ "$HIGHEST_CROSSED" -gt "$HIGHEST_SHOWN" ] 2>/dev/null; then
      ZONE_HIT=1
      # Mark all crossed zones so they don't re-trigger individually
      for Z in $(echo "$RULES_ZONES" | tr ',' ' '); do
        if [ "$PCT" -ge "$Z" ] 2>/dev/null; then
          grep -q "^${Z}$" "$SHOWN_FILE" 2>/dev/null || echo "$Z" >> "$SHOWN_FILE"
        fi
      done
    fi

    CADENCE_HIT=0
    if [ "$ZONE_HIT" = "1" ] || [ "$TURNS" -ge "$RULES_TURN_INTERVAL" ] || [ "$FIRST_TURN_INJECT" = "1" ]; then
      CADENCE_HIT=1
    fi

    if [ "$ROUTING_MODE" = "additive" ]; then
      # Verbatim original — byte-identical to legacy behaviour (AC#4).
      if [ "$CADENCE_HIT" = "1" ]; then
        RULES_BLOCK="[rules — context ${PCT}%]
${RULES_TEXT}"
      fi
    else
      # decompose: DISCIPLINE always; TOOLS on cadence UNLESS a supersede route
      # already carried that context this turn (§5.3/§8/AC#4,#10).
      RULES_BLOCK="[rules — context ${PCT}%]
${RULES_DISCIPLINE_TEXT}"
      if [ "$CADENCE_HIT" = "1" ] && [ "$SUPERSEDE_FIRED" != "1" ]; then
        RULES_BLOCK="${RULES_BLOCK}
${RULES_TOOLS_TEXT}"
      fi
    fi

    # Counter bookkeeping: reset on cadence-hit (keeps the period stable even if
    # TOOLS was suppressed this turn); otherwise persist incremented count.
    if [ "$CADENCE_HIT" = "1" ]; then
      echo "0" > "$TURN_FILE"
    else
      echo "$TURNS" > "$TURN_FILE"
    fi
  fi

  # ── Compose <system-reminder> ───────────────────────────
  COMBINED=""
  if [ -n "$MEMORY_BLOCK" ]; then COMBINED="$MEMORY_BLOCK"; fi
  if [ -n "$RULES_BLOCK" ]; then
    if [ -n "$COMBINED" ]; then COMBINED="$COMBINED

$RULES_BLOCK"
    else COMBINED="$RULES_BLOCK"; fi
  fi
  if [ -n "$ROUTE_BLOCK" ]; then
    if [ -n "$COMBINED" ]; then COMBINED="$COMBINED

$ROUTE_BLOCK"
    else COMBINED="$ROUTE_BLOCK"; fi
  fi
  if [ -n "$PENDING_BLOCK" ]; then
    if [ -n "$COMBINED" ]; then COMBINED="$COMBINED

$PENDING_BLOCK"
    else COMBINED="$PENDING_BLOCK"; fi
  fi

  if [ -n "${EXTERNAL_BLOCK:-}" ]; then
    if [ -n "$COMBINED" ]; then COMBINED+=$'\n\n'; fi
    COMBINED+="$EXTERNAL_BLOCK"
  fi
  if [ -n "$COMBINED" ]; then
    echo "<system-reminder>"
    echo "$COMBINED"
    echo "</system-reminder>"
  fi
  exit 0
fi  # end of prompt-check mode

exit 0
