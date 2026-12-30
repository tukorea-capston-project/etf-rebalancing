#!/usr/bin/env bash
# 배포해도 되는 시각인지 검사한다. 평일 07:30–17:00 KST는 금지다(docs/infra.md 배포).
# 되면 0, 금지 시간대면 1로 끝난다. 테스트할 때만 시각("<요일 1~7> <HHMM>")을 인자로 준다.
set -euo pipefail

read -r weekday hhmm <<<"${1:-$(TZ=Asia/Seoul date '+%u %H%M')}"
now=$((10#$hhmm))
if ((weekday <= 5 && now >= 730 && now < 1700)); then
  echo "배포 금지 시간대입니다(평일 07:30–17:00 KST). 17:05 예약 실행에서 배포합니다."
  exit 1
fi
echo "배포할 수 있는 시각입니다."
