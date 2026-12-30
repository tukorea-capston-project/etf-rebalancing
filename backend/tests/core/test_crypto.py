import base64
import json
import os
from typing import Any

import pytest
from pydantic import SecretStr

from app.core.crypto import CryptoError, KmsMasterKey, LocalMasterKey, decrypt, encrypt


def master() -> LocalMasterKey:
    return LocalMasterKey(SecretStr(base64.b64encode(os.urandom(32)).decode()))


def test_암호화한_값을_되돌리고_원문은_남기지_않는다() -> None:
    key = master()
    stored = encrypt(key, "비밀-1234", "1:mock:credential")
    assert "1234" not in stored
    assert decrypt(key, stored, "1:mock:credential") == "비밀-1234"
    assert stored != encrypt(key, "비밀-1234", "1:mock:credential")


def test_다른_사용자의_행으로_옮기거나_마스터키가_다르면_읽을_수_없다() -> None:
    key = master()
    stored = encrypt(key, "값", "1:mock:credential")
    with pytest.raises(CryptoError):
        decrypt(key, stored, "2:mock:credential")
    with pytest.raises(CryptoError):
        decrypt(master(), stored, "1:mock:credential")


@pytest.mark.parametrize("value", ["", "짧다", base64.b64encode(b"short").decode()])
def test_로컬_키_형식이_틀리면_이유를_알린다(value: str) -> None:
    with pytest.raises(CryptoError, match="CREDENTIAL_LOCAL_KEY"):
        LocalMasterKey(SecretStr(value))


def test_KMS로_감싼_값은_로컬_키로_읽지_않는다(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeKms:
        def generate_data_key(self, **kwargs: Any) -> dict[str, bytes]:
            assert kwargs == {"KeyId": "key-id", "KeySpec": "AES_256"}
            return {"Plaintext": b"k" * 32, "CiphertextBlob": b"wrapped"}

        def decrypt(self, **kwargs: Any) -> dict[str, bytes]:
            assert kwargs == {"KeyId": "key-id", "CiphertextBlob": b"wrapped"}
            return {"Plaintext": b"k" * 32}

    monkeypatch.setattr("boto3.client", lambda name: FakeKms())
    kms = KmsMasterKey("key-id")
    stored = encrypt(kms, "값", "x")
    assert json.loads(stored)["provider"] == "kms"
    assert decrypt(kms, stored, "x") == "값"
    with pytest.raises(CryptoError, match="kms"):
        decrypt(master(), stored, "x")
