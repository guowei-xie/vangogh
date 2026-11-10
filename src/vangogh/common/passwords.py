"""本地账号密码哈希（标准库 hashlib.scrypt，不引入额外依赖）。

存储格式：``scrypt$<n>$<r>$<p>$<salt_b64>$<hash_b64>``——参数随哈希一起落库，
日后调高成本参数时旧哈希仍可校验。校验用 hmac.compare_digest 做常量时间比较。
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import secrets

_SCHEME = "scrypt"
# n=2**14, r=8, p=1：OWASP 推荐的 scrypt 下限，单次约 50ms / 16MB 内存。
_N = 2**14
_R = 8
_P = 1
_DKLEN = 64
_SALT_BYTES = 16

MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 128


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _derive(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=_DKLEN,
        maxmem=256 * 1024 * 1024,
    )


def validate_password_policy(password: str) -> None:
    """长度 8~128；不做字符类别强制（长度比复杂度规则更有效）。不合规抛 ValueError。"""
    if len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"密码至少 {MIN_PASSWORD_LEN} 位")
    if len(password) > MAX_PASSWORD_LEN:
        raise ValueError(f"密码最多 {MAX_PASSWORD_LEN} 位")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = _derive(password, salt, _N, _R, _P)
    return f"{_SCHEME}${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """校验明文与存储哈希是否匹配；存储为空或格式非法一律 False（不抛错）。"""
    if not stored:
        return False
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != _SCHEME:
            return False
        expected = _unb64(hash_b64)
        actual = _derive(password, _unb64(salt_b64), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# 用户不存在时也跑一次等价开销的哈希，抹平「用户是否存在」的响应时间差（防枚举）。
@functools.cache
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def burn_time(password: str) -> None:
    verify_password(password, _dummy_hash())
