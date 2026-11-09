"""Deterministic synthetic credentials; no credential values are stored in Git.

The public seed deliberately makes these unsuitable as real credentials. DER
encoding keeps the PEM fixtures parseable without an additional crypto package.
"""

import base64
from functools import lru_cache
import math
import random
import string


def der(tag: int, payload: bytes) -> bytes:
    size = len(payload)
    length = bytes([size]) if size < 128 else size.to_bytes((size.bit_length() + 7) // 8, "big")
    if size >= 128:
        length = bytes([128 + len(length)]) + length
    return bytes([tag]) + length + payload


def integer(value: int) -> bytes:
    encoded = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return der(2, b"\x00" + encoded if encoded[0] & 128 else encoded)


def sequence(*values: bytes) -> bytes:
    return der(48, b"".join(values))


def pem(label: str, value: bytes) -> str:
    encoded = base64.b64encode(value).decode()
    lines = "\n".join(encoded[offset:offset + 64] for offset in range(0, len(encoded), 64))
    return f"-----BEGIN {label}-----\n{lines}\n-----END {label}-----\n"


def prime(rng: random.Random) -> int:
    """Find a reproducible 1024-bit probable prime for an unused RSA fixture."""
    small_primes = (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47)
    while True:
        candidate = rng.getrandbits(1024) | (1 << 1023) | (1 << 1022) | 1
        if any(candidate % divisor == 0 for divisor in small_primes):
            continue
        odd, power = candidate - 1, 0
        while odd % 2 == 0:
            odd //= 2
            power += 1
        for base in small_primes:
            value = pow(base, odd, candidate)
            if value in (1, candidate - 1):
                continue
            for _ in range(power - 1):
                value = pow(value, 2, candidate)
                if value == candidate - 1:
                    break
            else:
                break
        else:
            return candidate


@lru_cache(maxsize=13)
def synthetic_value(key_id: str, key_type: str, seed: int) -> str:
    rng = random.Random(f"secret-filter-public-fixture:{seed}:{key_id}:{key_type}")

    def token(size, alphabet=string.ascii_letters + string.digits):
        return "".join(rng.choice(alphabet) for _ in range(size))

    if key_type == "google_api_key":
        return "AIza" + token(35, string.ascii_letters + string.digits + "_-")
    if key_type in ("postgres_uri", "mongodb_uri", "smtp_credentials"):
        scheme, port, path = {"postgres_uri": ("postgresql", 5432, "/app"),
                              "mongodb_uri": ("mongodb", 27017, "/app"),
                              "smtp_credentials": ("smtp", 587, "")}[key_type]
        return f"{scheme}://audit_user:{token(24)}@service.example.invalid:{port}{path}"
    if key_type == "firecrawl_api_key":
        return "fc-" + token(32, string.hexdigits[:16])
    if key_type == "perplexity_api_key":
        return "pplx-" + token(48)
    if key_type == "brave_api_key":
        return "BSA" + token(28, string.ascii_letters + string.digits + "_")
    if key_type == "telegram_bot_token":
        return str(rng.randrange(10**9, 10**10)) + ":" + token(35, string.ascii_letters + string.digits + "_-")
    if key_type == "azure_storage_key":
        return base64.b64encode(rng.randbytes(64)).decode()
    if key_type == "openweathermap_token":
        return token(32, string.hexdigits[:16])
    if key_type == "openai_api_key":
        return "sk-" + token(32)
    if key_type == "private_key_generic":
        # RFC 5915 ECPrivateKey inside a PKCS8 PrivateKeyInfo. The public key is optional.
        order = int("ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551", 16)
        scalar = rng.randrange(1, order).to_bytes(32, "big")
        algorithm = sequence(der(6, bytes.fromhex("2a8648ce3d0201")),
                             der(6, bytes.fromhex("2a8648ce3d030107")))
        return pem("PRIVATE KEY", sequence(integer(0), algorithm,
                                           der(4, sequence(integer(1), der(4, scalar)))))
    if key_type == "rsa_private_key":
        exponent = 65537
        while True:
            p, q = prime(rng), prime(rng)
            phi = (p - 1) * (q - 1)
            if p != q and math.gcd(exponent, phi) == 1:
                break
        private = pow(exponent, -1, phi)
        return pem("RSA PRIVATE KEY", sequence(*(integer(value) for value in (
            0, p * q, exponent, private, p, q, private % (p - 1), private % (q - 1), pow(q, -1, p)))))
    raise ValueError(f"Unknown synthetic credential type: {key_type}")
