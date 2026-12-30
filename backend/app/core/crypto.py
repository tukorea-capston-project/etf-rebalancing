"""봉투 암호화. 값은 데이터 키(AES-256-GCM)로, 데이터 키는 마스터키로 암호화한다(docs/trading.md 저장).

마스터키는 EC2에서는 AWS KMS, 팀원 PC에서는 .env의 CREDENTIAL_LOCAL_KEY다. DB에는 암호문만 남는다.
"""

import base64
import json
import os
from functools import lru_cache
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

from app.core.config import get_settings

_KEY_BYTES = 32
_NONCE_BYTES = 12


class CryptoError(Exception):
    """암호화·복호화할 수 없다. 메시지에 원문을 넣지 않는다."""


class MasterKey(Protocol):
    name: str

    def new_data_key(self) -> tuple[bytes, bytes]:
        """(데이터 키 원문, 마스터키로 암호화한 데이터 키)."""
        ...

    def unwrap(self, wrapped: bytes) -> bytes: ...


class LocalMasterKey:
    name = "local"

    def __init__(self, encoded: SecretStr) -> None:
        try:
            key = base64.b64decode(encoded.get_secret_value(), validate=True)
        except ValueError:
            key = b""
        if len(key) != _KEY_BYTES:
            raise CryptoError(
                ".env의 CREDENTIAL_LOCAL_KEY가 없거나 형식이 다릅니다(32바이트를 base64로 "
                "적은 값). `uv run python -m app.core.crypto`로 만들 수 있습니다."
            )
        self._key = AESGCM(key)

    def new_data_key(self) -> tuple[bytes, bytes]:
        key, nonce = os.urandom(_KEY_BYTES), os.urandom(_NONCE_BYTES)
        return key, nonce + self._key.encrypt(nonce, key, None)

    def unwrap(self, wrapped: bytes) -> bytes:
        return self._key.decrypt(wrapped[:_NONCE_BYTES], wrapped[_NONCE_BYTES:], None)


class KmsMasterKey:
    """EC2의 IAM 역할로만 쓸 수 있다."""

    name = "kms"

    def __init__(self, key_id: str) -> None:
        import boto3  # EC2에서만 쓰므로 필요할 때 읽는다

        self._key_id = key_id
        self._client = boto3.client("kms")

    def new_data_key(self) -> tuple[bytes, bytes]:
        made = self._client.generate_data_key(KeyId=self._key_id, KeySpec="AES_256")
        return made["Plaintext"], made["CiphertextBlob"]

    def unwrap(self, wrapped: bytes) -> bytes:
        found = self._client.decrypt(CiphertextBlob=wrapped, KeyId=self._key_id)
        return found["Plaintext"]


@lru_cache
def get_master_key() -> MasterKey:
    settings = get_settings()
    if settings.credential_key_provider == "kms":
        return KmsMasterKey(settings.kms_key_id)
    return LocalMasterKey(settings.credential_local_key)


def encrypt(master: MasterKey, value: str, context: str) -> str:
    """context(누구의 무엇인지)가 다르면 복호화되지 않는다. 암호문을 다른 사용자 행으로 옮겨도 못 쓴다."""
    key, wrapped = master.new_data_key()
    nonce = os.urandom(_NONCE_BYTES)
    data = AESGCM(key).encrypt(nonce, value.encode(), context.encode())
    return json.dumps(
        {
            "provider": master.name,
            "key": base64.b64encode(wrapped).decode(),
            "data": base64.b64encode(nonce + data).decode(),
        }
    )


def decrypt(master: MasterKey, stored: str, context: str) -> str:
    box = json.loads(stored)
    if box["provider"] != master.name:
        raise CryptoError(
            f"{box['provider']} 마스터키로 암호화한 값이라 이 서버에서는 읽을 수 없습니다."
        )
    data = base64.b64decode(box["data"])
    try:
        key = master.unwrap(base64.b64decode(box["key"]))
        plain = AESGCM(key).decrypt(
            data[:_NONCE_BYTES], data[_NONCE_BYTES:], context.encode()
        )
    except InvalidTag as e:
        raise CryptoError("저장된 값을 복호화할 수 없습니다.") from e
    return plain.decode()


if __name__ == "__main__":
    print(base64.b64encode(os.urandom(_KEY_BYTES)).decode())
