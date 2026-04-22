#!/usr/bin/env bash
# Per-minute heartbeat for a long crawl-focused run.
#
# Usage:
#   scripts/crawl-heartbeat.sh [LOG_PATH] [TARGET_SITES] [TAIL_N]
#
# Defaults:
#   LOG_PATH      /tmp/pipeline-step1.log
#   TARGET_SITES  10
#   TAIL_N        4   (most recent N sites shown per heartbeat)
#
# Designed to be wrapped in a Claude Code Monitor task or run standalone.
# Each iteration emits one summary line plus one row per active site:
#   [heartbeat HH:MM:SS] sites_started=N/TARGET
#     - {host}: {done}/{total} | last={url} | per_cat={...}

set -u
LOG=${1:-/tmp/pipeline-step1.log}
TARGET=${2:-10}
TAIL_N=${3:-4}

while true; do
  sites=$(grep -c "focused site=" "$LOG" 2>/dev/null)
  : "${sites:=0}"
  echo "[heartbeat $(date +%H:%M:%S)] sites_started=${sites}/${TARGET}"
  grep "focused site=" "$LOG" 2>/dev/null \
    | awk -F'site=' '{print $2}' | awk '{print $1}' \
    | awk -F'/' '{print $3}' | tail -"$TAIL_N" | while IFS= read -r host; do
      [ -z "$host" ] && continue
      bare=${host#www.}
      total=$(grep "focused site=.*${host}" "$LOG" | tail -1 \
        | sed -n 's/.*total_candidates=\([0-9]*\).*/\1/p')
      per_cat=$(grep "focused site=.*${host}" "$LOG" | tail -1 \
        | sed -n "s/.*per_category=\({[^}]*}\).*/\1/p")
      done_p=$(grep -c -E "\[COMPLETE\] . https?://(www\.)?${bare}/" "$LOG")
      : "${done_p:=0}"
      : "${total:=?}"
      last=$(grep -E "\[COMPLETE\] . https?://(www\.)?${bare}/" "$LOG" \
        | tail -1 | sed 's/.*● //' | awk '{print $1}')
      echo "  - ${bare}: ${done_p}/${total} | last=${last:-(none)} | per_cat=${per_cat}"
    done
  sleep 60
done
