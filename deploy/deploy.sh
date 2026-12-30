#!/usr/bin/env bash
# EC2에서 새 버전을 띄운다. CD가 SSM으로 부르고, 사람이 직접 실행해도 된다.
#   sudo deploy/deploy.sh <커밋 SHA>
# 순서: 배포 시각·필수 설정 검사 → 그 커밋으로 전환 → 이미지 받기 → 마이그레이션 → 다시 띄우기
# 되돌리기: 이전 커밋 SHA로 다시 실행한다. 마이그레이션은 되돌리지 않는다(docs/infra.md 배포).
set -euo pipefail

# .env의 값. 따옴표는 벗긴다
setting() { sed -n "s/^$1=//p" .env | tail -1 | tr -d "\"'\r"; }

# 빠지면 컨테이너가 뜨지 못하거나 기능이 멈추는 값을, 서버를 바꾸기 전에 확인한다
check_env() {
  local profiles need=(POSTGRES_PASSWORD) missing=() key
  profiles=",$(setting COMPOSE_PROFILES),"
  if [[ "$profiles" == *,app,* ]]; then
    need+=(KRX_API_KEY)
    if [[ "$(setting CREDENTIAL_KEY_PROVIDER)" == kms ]]; then
      need+=(KMS_KEY_ID)
    else
      need+=(CREDENTIAL_LOCAL_KEY)
    fi
  fi
  [[ "$profiles" == *,public,* ]] && need+=(ORIGIN_DOMAIN ACME_EMAIL)
  for key in "${need[@]}"; do
    [[ -n "$(setting "$key")" ]] || missing+=("$key")
  done
  if ((${#missing[@]})); then
    echo ".env에 값이 없습니다: ${missing[*]}"
    exit 2
  fi
}

prepare() {
  local sha="$1"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "커밋 SHA 40자를 주세요: $sha"; exit 2; }
  check_env
  # CI가 도는 동안 금지 시간대에 들어갔을 수 있어 바꾸기 직전에 다시 본다
  deploy/deploy_window.sh
  # SSM은 root로 실행하므로 다른 사용자가 받은 저장소도 다룰 수 있게 한다
  local git=(git -c "safe.directory=$PWD")
  "${git[@]}" fetch --quiet origin main
  "${git[@]}" merge-base --is-ancestor "$sha" origin/main || {
    echo "main에 없는 커밋입니다: $sha"
    exit 2
  }
  "${git[@]}" checkout --quiet --detach "$sha"
}

compose() { docker compose --env-file .env -f deploy/compose.yaml "$@"; }

start() {
  local sha="$1"
  export IMAGE_TAG="$sha"
  compose --profile migrate pull --quiet
  compose up -d --wait db
  compose run --rm migrate
  # 재부팅하거나 손으로 다시 띄워도 같은 버전이 뜨게 .env에 남긴다
  if grep -q '^IMAGE_TAG=' .env; then
    sed -i "s/^IMAGE_TAG=.*/IMAGE_TAG=$sha/" .env
  else
    printf '\nIMAGE_TAG=%s\n' "$sha" >>.env
  fi
  compose up -d --wait --remove-orphans
  docker image prune --all --force --filter "until=336h" >/dev/null
  compose ps
  echo "배포했습니다: $sha"
}

# checkout이 이 파일을 바꾸므로, 함수로 다 읽어 둔 뒤 새 파일로 이어서 실행한다
main() {
  cd "$(dirname "$0")/.."
  if [[ "${1:-}" == --start ]]; then
    start "$2"
  else
    prepare "${1:?커밋 SHA를 주세요}"
    exec deploy/deploy.sh --start "$1"
  fi
  exit
}
main "$@"
