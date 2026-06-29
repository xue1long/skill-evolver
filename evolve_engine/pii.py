"""
pii.py - 独立 PII 脱敏模块

提供 sanitize / redact_string / is_sensitive_key / redact_email 公开函数，
与其他模块解耦，避免循环依赖。
"""
from __future__ import annotations

import re
from typing import Any


SENSITIVE_KEY_PATTERNS = [
    re.compile(r"api[_-]?key", re.IGNORECASE),
    re.compile(r"password", re.IGNORECASE),
    re.compile(r"secret", re.IGNORECASE),
    re.compile(r"token", re.IGNORECASE),
    re.compile(r"credential", re.IGNORECASE),
]

EMAIL_PATTERN = re.compile(r"[\w.-]+@[\w.-]+")
BEARER_PATTERN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+")


def is_sensitive_key(key: str) -> bool:
    """判断键名是否包含敏感字段（api_key/password/secret/token/credential）"""
    return any(p.search(str(key)) for p in SENSITIVE_KEY_PATTERNS)


def redact_email(s: str) -> str:
    """将字符串中邮箱替换为 [EMAIL]"""
    return EMAIL_PATTERN.sub("[EMAIL]", s)


def redact_string(s: str) -> str:
    """对单个字符串脱敏：邮箱 + Bearer token"""
    s = EMAIL_PATTERN.sub("[EMAIL]", s)
    s = BEARER_PATTERN.sub(r"\1[REDACTED]", s)
    return s


def sanitize(obj: Any) -> Any:
    """递归脱敏 PII。

    - dict：键名命中敏感词则值替换为 [REDACTED]，否则递归处理值
    - list：逐项递归
    - str：邮箱 / Bearer token 替换
    - 其他：原样返回
    """
    if isinstance(obj, dict):
        return {
            k: ("[REDACTED]" if is_sensitive_key(k) else sanitize(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [sanitize(x) for x in obj]
    if isinstance(obj, str):
        return redact_string(obj)
    return obj


if __name__ == "__main__":
    sample = {
        "api_key": "sk-abc123",
        "user": "alice",
        "password": "p@ssw0rd",
        "contact": "user@example.com",
        "nested": {"token": "tk_xyz", "ok": 1},
        "items": [{"secret": "shh", "name": "bob"}],
        "header": "Authorization: Bearer abcdef.token_xyz",
    }
    import json
    print(json.dumps(sanitize(sample), ensure_ascii=False, indent=2))
