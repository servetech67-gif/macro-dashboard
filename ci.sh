#!/usr/bin/env bash
# GitHub Actions의 저장 절차. main에는 코드만 있고, 자료는 state 브랜치에 암호화한 묶음으로만 둔다.
#   ci.sh open   state 브랜치를 받아 푼다
#   ci.sh close  다시 잠가 state 브랜치에 올리고 site/를 만든다. 부모 없는 커밋 하나로 덮어써 옛 자료가 이력에 쌓이지 않는다
set -Eeuo pipefail
cd "$(dirname "$0")"
case "$1" in
open)
  mkdir -p state
  git fetch -q --depth 1 origin state
  git show FETCH_HEAD:state.bin > state/state.bin
  git show FETCH_HEAD:ai_usage.enc > state/ai_usage.enc 2> /dev/null || rm -f state/ai_usage.enc
  python vault.py open
  ;;
close)
  python vault.py close
  TREE=$(for f in state/*; do printf '100644 blob %s\t%s\n' "$(git hash-object -w "$f")" "$(basename "$f")"; done | git mktree)
  git push -q --force origin "$(git -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" commit-tree "$TREE" -m "암호화된 자료"):refs/heads/state"
  ;;
*) echo "open 또는 close"; exit 2 ;;
esac
