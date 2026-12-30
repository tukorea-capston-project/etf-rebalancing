"""조사 붙이기 테스트."""

import pytest

from app.core.messages import josa


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("국고채10년", "국고채10년은"),
        ("반도체", "반도체는"),
        ("코스피200", "코스피200은"),
        ("니케이225", "니케이225는"),
        ("IT", "IT는"),
    ],
)
def test_이름에_맞는_조사를_붙인다(word: str, expected: str) -> None:
    assert josa(word, "은는") == expected
