"""자기 PC의 Ollama로 요청 해석을 시험한다. DB는 쓰지 않는다.

`backend/`에서: uv run python -m app.strategy "100만원 있는데 S&P 30% 넣어주세요"
"""

import sys
from pprint import pprint

from app.core.config import get_settings
from app.core.llm import LlmError, OllamaClient
from app.strategy.config import load_catalog, load_policy
from app.strategy.parse import parse_request


def main() -> int:
    if len(sys.argv) != 2:
        print('사용법: uv run python -m app.strategy "문장"')
        return 2
    client = OllamaClient.from_settings(get_settings())
    try:
        result = parse_request(
            client, sys.argv[1], catalog=load_catalog(), policy=load_policy()
        )
    except LlmError as e:
        print(f"실패: {e}")
        return 1
    print("요청 종류:", ", ".join(result.intents))
    for item in result.out_of_scope:
        print(f"담을 수 없음: {item.quote} ({item.reason})")
    pprint(result.slots)
    for reason in result.rejected:
        print("버린 값:", reason)
    print("시도 횟수:", [c.attempts for c in result.calls])
    return 0


if __name__ == "__main__":
    sys.exit(main())
