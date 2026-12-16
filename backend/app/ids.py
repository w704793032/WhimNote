import random
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def ulid() -> str:
    """生成 ULID（26 字符，字典序即时间序）。"""
    millis = int(time.time() * 1000)
    # 48 位时间戳编码为 10 个 base32 字符（左移 2 位补齐 50 位）
    value = millis << 2
    ts = "".join(_ALPHABET[(value >> (5 * (9 - i))) & 31] for i in range(10))
    rand = "".join(_ALPHABET[random.randint(0, 31)] for _ in range(16))
    return ts + rand