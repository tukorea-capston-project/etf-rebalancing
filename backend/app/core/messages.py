"""사용자에게 보여 주는 문장을 만들 때 함께 쓰는 도구."""


class InputError(ValueError):
    """요청 값이 잘못됐다. 메시지를 사용자에게 그대로 보여 준다."""


# 이름 끝의 숫자와 영문을 읽을 때 받침이 있는 것("TOP10"의 십, "150"의 십, "AL"의 엘)
_CLOSED = set("013678LMNRlmnr")


def josa(word: str, pair: str) -> str:
    """이름 뒤에 맞는 조사를 붙인다. josa("코스피200", "은는") → "코스피200은"."""
    last = word.rstrip(")] ")[-1:]
    closed = (ord(last) - 0xAC00) % 28 > 0 if "가" <= last <= "힣" else last in _CLOSED
    return word + (pair[0] if closed else pair[1])
