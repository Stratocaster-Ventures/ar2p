import re

from ar2p.mandate import code_prefix, generate_code, normalize_code, verify_code


def test_generated_code_format_and_storage_fields() -> None:
    new = generate_code()
    code = new.code.get_secret_value()
    assert re.fullmatch(r"MDT-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}", code)
    assert new.prefix == code[4:8]
    assert new.hash.startswith("$argon2id$")
    assert code not in new.hash and code[4:8] + code[9:] not in new.hash
    assert code not in repr(new)  # SecretStr keeps it out of logs and reprs


def test_verify_accepts_pasted_variants_and_rejects_others() -> None:
    new = generate_code()
    code = new.code.get_secret_value()
    assert verify_code(code, new.hash)
    assert verify_code(code.lower().replace("-", " "), new.hash)
    assert code_prefix(code.lower()) == new.prefix
    other = generate_code()
    assert not verify_code(other.code.get_secret_value(), new.hash)


def test_crockford_lookalikes_decode() -> None:
    assert normalize_code("MDT-OIL0-1111") == "01101111"


def test_malformed_codes_never_verify() -> None:
    h = generate_code().hash
    for bad in ["", "MDT-", "MDT-1234-567", "MDT-1234-5678\n9", "MDT-UUUU-UUUU", "x" * 1000]:
        assert normalize_code(bad) is None
        assert code_prefix(bad) is None
        assert not verify_code(bad, h)
    assert not verify_code(generate_code().code.get_secret_value(), "not-a-hash")


def test_unknown_prefix_still_runs_argon2_and_fails() -> None:
    import time

    code = generate_code().code.get_secret_value()
    verify_code(code, None)  # warm the dummy hash
    t0 = time.perf_counter()
    assert not verify_code(code, None)
    miss = time.perf_counter() - t0
    assert miss > 0.005  # an Argon2 verify ran; a bare `return False` takes microseconds
