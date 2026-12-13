#!/bin/bash
# brain-sync.sh — sync the vault with GitHub.
# Triggered by: SessionEnd hook (auto mode), /brain-sync slash command (manual mode).
# Soft-fail in auto mode — never block the session. Always exit 0.
#
# Push-only sync diverged silently the moment a second machine (or a manual push)
# touched the vault, so we rebase first. A rebase that cannot be resolved
# mechanically is ABORTED, never auto-resolved: the vault is the user's memory and
# SessionEnd has no output channel to ask. The alarm is raised through two files
# that brain-session-start.sh and sb-line.sh read.
#
# Budget: SessionEnd allows 40s (install_lib._hooks_block). Both network steps are
# capped at SB_GIT_TIMEOUT (15s each), leaving room for add/commit on a large vault.
# The push budget went 30s -> 15s for that reason, and push is SKIPPED whenever the
# rebase step failed: after a conflict abort the local branch is behind, so a push
# could only be a non-fast-forward rejection or, worse, a force.
#
# Single-writer lock: SessionEnd has NO matcher in install_lib._hooks_block, so it
# fires in EVERY window. Two windows closing together used to be harmless (add /
# commit / push are idempotent enough), but `git rebase --abort` is not: the second
# process would abort the in-flight rebase of the first one inside the live vault.

VAULT="${SYMBIOSIS_BRAIN_VAULT:-$HOME/symbiosis-brain-vault}"
MODE="${1:-auto}"
SB_TMP="${TMPDIR:-${TEMP:-/tmp}}"
SB_GIT_TIMEOUT="${SYMBIOSIS_BRAIN_SYNC_GIT_TIMEOUT:-15}"
SYNC_MARKER="$SB_TMP/brain-sync-failed"
SYNC_LOG="$SB_TMP/brain-sync-errors.log"
SYNC_LOCK="$SB_TMP/brain-sync.lock"

# Reap a lock left behind by a killed process (mkdir locks do not self-clear).
# 5 min > the 40s hook budget by a wide margin, so this can only hit a corpse.
find "$SB_TMP" -maxdepth 1 -name 'brain-sync.lock' -type d -mmin +5 \
     -exec rm -rf {} + 2>/dev/null

# Single writer. Losing the race is a normal outcome, not an error: exit quietly,
# leave no marker (the winner will write one if the sync actually fails).
mkdir "$SYNC_LOCK" 2>/dev/null || exit 0
trap 'rmdir "$SYNC_LOCK" 2>/dev/null' EXIT

# Soft-fail guards
[ ! -d "$VAULT/.git" ] && exit 0
cd "$VAULT" 2>/dev/null || exit 0
git remote get-url origin >/dev/null 2>&1 || exit 0

STAGE=""
CONFLICTS=""
INBOX=global/projects/autolearn-inbox.md

rebase_in_progress() {
  [ -d "$(git rev-parse --git-path rebase-merge 2>/dev/null)" ] || \
  [ -d "$(git rev-parse --git-path rebase-apply 2>/dev/null)" ]
}

# Read a stage verbatim; mask only the single-line provenance scalar in frontmatter.
read_inbox_stage() {
  local raw rest field=$'\nwritten_by: ' pattern
  pattern="$field"'("[^"\\[:cntrl:]]*")'$'\n'
  if IFS= read -r -d '' raw < "$1"; then return 1; fi  # NUL is not text
  [[ $raw == "$OPEN"*"$CLOSE"* ]] || return 1
  rest=${raw#"$OPEN"}
  header=$'\n'${rest%%"$CLOSE"*}$'\n'
  body=${rest#*"$CLOSE"}
  original_header=$OPEN${rest%%"$CLOSE"*}$CLOSE
  stamp=""
  if [[ $header =~ $pattern ]]; then
    stamp=${BASH_REMATCH[1]}
    local stamp_line="$field$stamp"$'\n'
    [[ ${header%%"$stamp_line"*} != *$'\nwritten_by:'* &&
       $'\n'${header#*"$stamp_line"} != *$'\nwritten_by:'* ]] || return 1
    header=${header/"$stamp_line"/"$field"$'\n'}
  fi
}

resolve_inbox_append() (
  local OPEN=$'---\n' CLOSE=$'\n---\n'
  local header body original_header stamp base_header base_body base_stamp
  local upstream_header upstream_tail local_tail index_entries entry stage
  local blob="$SYNC_LOCK/inbox-blob" merged="$SYNC_LOCK/inbox-merged"
  trap 'rm -f -- "$blob" "$merged"' EXIT

  # Only an ordinary three-stage content conflict, not a deletion or a mode change.
  [ "$CONFLICTS" = "$INBOX" ] && [ -f "$INBOX" ] && [ ! -L "$INBOX" ] || return 1
  index_entries=$(git ls-files --unmerged -- "$INBOX") || return 1
  while IFS= read -r entry; do
    [[ $entry == '100644 '* ]] || return 1
  done <<< "$index_entries"
  for stage in 1 2 3; do
    git show ":$stage:$INBOX" > "$blob" && read_inbox_stage "$blob" || return 1
    if [ "$stage" = 1 ]; then
      base_header=$header base_body=$body base_stamp=$stamp
      [[ $base_body == *$'\n' ]] || return 1
    else
      [[ $header == "$base_header" && $body == "$base_body"* &&
         $body != "$base_body" && $body == *$'\n' ]] || return 1
      if [ "$stage" = 2 ]; then
        upstream_header=$original_header upstream_tail=${body#"$base_body"}
      fi
    fi
  done

  local_tail=${body#"$base_body"}
  [[ $local_tail == $'\n'* && $upstream_tail == $'\n'* ]] || return 1
  # Overlapping text or fenced Markdown is not a pair of independent appends.
  awk '
    /```|~~~/ { bad = 1 }
    /^[[:space:]]*$/ || /^\*— / { next }
    FNR == NR { seen[$0] = 1; next }
    $0 in seen { bad = 1 }
    END { exit bad }
  ' <(printf '%s' "$local_tail") <(printf '%s' "$upstream_tail") || return 1

  # Keep the replayed append first so the next local commit still has its prefix.
  [ "$stamp" != "$base_stamp" ] || original_header=$upstream_header
  printf '%s%s%s' "$original_header" "$body" "$upstream_tail" > "$merged" &&
    mv -f -- "$merged" "$INBOX" && git add -- "$INBOX"
)

# The alarm: one entry appended to the log, exactly one line in the marker, and a word
# on stdout in manual mode. A function because the not-ours guard below has to fire it
# and leave at once — before anything touches the index.
raise_alarm() {
  local at
  at=$(date -Iseconds 2>/dev/null || date '+%Y-%m-%dT%H:%M:%S')
  {
    printf '%s mode=%s stage=%s\n' "$at" "$MODE" "$STAGE"
    if [ -n "$CONFLICTS" ]; then printf 'Conflicting paths:\n%s\n' "$CONFLICTS"; fi
    git status -sb 2>&1 | head -5
  } >> "$SYNC_LOG" 2>/dev/null
  # Alarm marker — exactly one line, read by brain-session-start.sh and sb-line.sh.
  printf 'stage=%s at=%s\n' "$STAGE" "$at" > "$SYNC_MARKER" 2>/dev/null
  if [ "$MODE" = "manual" ]; then
    echo "brain-sync: $STAGE failed — see $SYNC_LOG"
    if [ -n "$CONFLICTS" ]; then printf 'Conflicting paths:\n%s\n' "$CONFLICTS"; fi
  fi
  return 0
}

# Anything half-finished that was ALREADY here when we arrived is not ours — the
# owner mid-rebase or mid-merge in the vault, or a corpse from a crash. Never abort
# it, never reset over it, never pile onto it: raise the alarm and stop.
#
# This runs BEFORE `git add -A`, and that order is the whole point. Staging an
# unmerged tree resolves it with the `<<<<<<<` markers still inside the files, and
# the commit below then FINISHES the merge of the owner behind their back (measured:
# two commits in the vault became four and MERGE_HEAD was gone). So the guard has to
# fire before the index is touched, not after.
if rebase_in_progress || [ -n "$(git ls-files --unmerged 2>/dev/null)" ]; then
  CONFLICTS=$(git diff --name-only --diff-filter=U)
  STAGE="conflict"
  raise_alarm
  exit 0
fi

# Stage and commit if there are uncommitted changes
git add -A 2>/dev/null
if ! git diff --cached --quiet 2>/dev/null; then
  TS=$(date '+%Y-%m-%d %H:%M')
  git commit -m "session: $TS" >/dev/null 2>&1
fi

# A remote that does not carry our branch yet has nothing to rebase onto: `git pull
# --rebase` fails with "couldn't find remote ref", the marker says stage=pull and the
# push below is skipped, so a vault pointed at a freshly created empty repository
# could never make its FIRST push. Detect that case and go straight to `push -u`.
#
# The cheap local test comes first — with a remote-tracking ref in hand no round trip
# is needed at all, which keeps the common path inside the SessionEnd budget.
# `ls-remote --exit-code` answers 2 for "no such branch"; any other non-zero is a
# network problem, and that must stay a pull failure rather than turn into a push.
BRANCH=$(git symbolic-ref --short HEAD 2>/dev/null)
FIRST_PUSH=0
if [ -n "$BRANCH" ] && \
   ! git rev-parse --verify --quiet "refs/remotes/origin/$BRANCH" >/dev/null 2>&1; then
  timeout "$SB_GIT_TIMEOUT" git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1
  [ "$?" = "2" ] && FIRST_PUSH=1
fi

push_vault() {  # honours MODE: manual lets the message of git itself through
  if [ "$FIRST_PUSH" = "1" ]; then
    if [ "$MODE" = "manual" ]; then
      timeout "$SB_GIT_TIMEOUT" git push -u origin "$BRANCH" 2>&1
    else
      timeout "$SB_GIT_TIMEOUT" git push -u origin "$BRANCH" >/dev/null 2>&1
    fi
  elif [ "$MODE" = "manual" ]; then
    timeout "$SB_GIT_TIMEOUT" git push 2>&1
  else
    timeout "$SB_GIT_TIMEOUT" git push >/dev/null 2>&1
  fi
}

# Rebase first. Git handles log.md via merge=union; only unambiguous inbox
# appends are resolved here. Everything else still stops for the owner.
#
# Only a rebase WE started can be aborted here — the not-ours guard above already
# left, so anything in progress at this point is ours. The lock keeps two windows
# apart; the guard keeps us off the rebase of the owner.
if [ "$FIRST_PUSH" = "0" ]; then
  if ! timeout "$SB_GIT_TIMEOUT" git pull --rebase --autostash >/dev/null 2>&1; then
    if rebase_in_progress; then
      STAGE="conflict"
      # Reserve time for the push and for aborting if a later commit is ambiguous.
      deadline=$((SECONDS + 5))
      while rebase_in_progress; do
        CONFLICTS=$(git diff --name-only --diff-filter=U)
        [ "$SECONDS" -lt "$deadline" ] && resolve_inbox_append || break
        remaining=$((deadline - SECONDS))
        [ "$remaining" -gt 0 ] || break
        if GIT_EDITOR=true timeout "$remaining" git rebase --continue >/dev/null 2>&1; then
          STAGE=""
          CONFLICTS=""
          break
        fi
      done
      if [ -n "$STAGE" ] && rebase_in_progress; then git rebase --abort >/dev/null 2>&1; fi
    else
      STAGE="pull"
    fi
  fi

  # Autostash pop conflict — a SEPARATE failure mode, and `git pull` reports it with
  # EXIT CODE 0 (measured 2026-08-25 on Git for Windows: the rebase itself
  # fast-forwarded, only re-applying the stash left `UU` behind), so the branch above
  # never sees it. Reachable only when the commit at the top did NOT run — no
  # user.email, a refusing pre-commit hook — leaving staged changes for --autostash
  # to take.
  # Recovery is `git reset --hard HEAD`, NOT `git checkout -- .`: checkout (even with
  # --force) refuses an unmerged path and leaves the tree dirty — also measured. The
  # autostash entry survives the reset ("Your changes are safe in the stash"), so
  # nothing unrecoverable is dropped, and the alarm tells the owner to `git stash pop`.
  if [ -z "$STAGE" ] && [ -n "$(git ls-files --unmerged 2>/dev/null)" ]; then
    CONFLICTS=$(git diff --name-only --diff-filter=U)
    git reset --hard HEAD >/dev/null 2>&1
    STAGE="conflict"
  fi
fi

if [ -z "$STAGE" ]; then
  push_vault || STAGE="push"
fi

if [ -n "$STAGE" ]; then
  raise_alarm
else
  rm -f "$SYNC_MARKER" 2>/dev/null
fi

exit 0
