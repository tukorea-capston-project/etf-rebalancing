#!/usr/bin/env bash
# deploy_window.sh의 경계 시각을 확인한다. CI가 실행한다.
set -euo pipefail
cd "$(dirname "$0")"

expect() { # <기대하는 종료 코드> <요일 HHMM>
  local code=0
  ./deploy_window.sh "$2" >/dev/null || code=$?
  [[ $code == "$1" ]] || { echo "실패: '$2'의 결과가 $1이 아니라 $code"; exit 1; }
}
expect 0 "1 0729"
expect 1 "1 0730"
expect 1 "3 0900"
expect 1 "5 1659"
expect 0 "5 1700"
expect 0 "6 1200"
expect 0 "7 0800"
echo "통과"
