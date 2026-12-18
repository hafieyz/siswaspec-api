import hashlib

import admin_auth as a

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # ASCII 12345678901234567890


def test_totp_rfc6238_vectors():
    assert a.totp(SECRET, 59 // 30) == "287082"
    assert a.totp(SECRET, 1111111109 // 30) == "081804"
    assert a.totp(SECRET, 1234567890 // 30) == "005924"


def test_matching_step_accepts_neighbours():
    now = 1111111109
    step = now // 30
    assert a.matching_step(SECRET, a.totp(SECRET, step - 1), now) == step - 1
    assert a.matching_step(SECRET, a.totp(SECRET, step), now) == step
    assert a.matching_step(SECRET, a.totp(SECRET, step + 1), now) == step + 1
    assert a.matching_step(SECRET, a.totp(SECRET, step + 2), now) is None
    assert a.matching_step(SECRET, "abc", now) is None
    assert a.matching_step(SECRET, "12345", now) is None


def test_matching_step_rejects_non_ascii_digits():
    # str.isdigit() accepts these; they must not be treated as codes.
    assert a.matching_step(SECRET, "٠٨١٨٠٤", 1111111109) is None
    assert a.matching_step(SECRET, "0818040", 1111111109) is None
    assert a.matching_step(SECRET, "081804\n", 1111111109) is None


def test_password_roundtrip():
    stored = a.hash_password("correct horse 12")
    assert stored.startswith("scrypt$16384$8$1$")
    assert a.verify_password("correct horse 12", stored) is True
    assert a.verify_password("wrong", stored) is False
    assert a.verify_password("x", "garbage") is False


def test_password_salt_is_random_and_overridable():
    assert a.hash_password("pw") != a.hash_password("pw")
    assert a.hash_password("pw", salt=b"s" * 16) == a.hash_password("pw", salt=b"s" * 16)


def test_verify_password_never_raises_on_malformed():
    good = a.hash_password("pw")
    parts = good.split("$")
    bad = [
        "",
        "scrypt$16384$8$1$onlyfive",
        good + "$extra",
        "scrypt$x$8$1$" + parts[4] + "$" + parts[5],
        "scrypt$16384$8$1$!!!notb64$" + parts[5],
        "scrypt$16384$8$1$" + parts[4] + "$!!!notb64",
        "bcrypt$16384$8$1$" + parts[4] + "$" + parts[5],
        "scrypt$0$8$1$" + parts[4] + "$" + parts[5],
        "scrypt$16384$8$1$$",
    ]
    for stored in bad:
        assert a.verify_password("pw", stored) is False


def test_session():
    v = a.make_session("k1", 1000)
    assert a.session_expiry("k1", v, 1001) == 1000 + 28800
    assert a.session_expiry("k1", v, 1000 + 28801) is None
    assert a.session_expiry("k2", v, 1001) is None
    assert a.session_expiry("k1", "99999999999." + v.split(".")[1], 1001) is None
    assert a.session_expiry("k1", "x", 1001) is None
    assert a.session_expiry("k1", "abc.def", 1001) is None
    assert a.session_expiry("k1", v.split(".")[0] + ".é", 1001) is None


def test_recovery_hash():
    assert a.recovery_hash("abcd-efgh") == hashlib.sha256(b"abcd-efgh").hexdigest()
