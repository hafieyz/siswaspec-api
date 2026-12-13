"""scripts/admin-setup.mjs produces values the API accepts.

Uses a made-up password generated here; no database needed. Skipped when
`node` is not on PATH.
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from admin_auth import matching_step, recovery_hash, totp, verify_password

NODE = shutil.which("node")
SCRIPT = Path(__file__).resolve().parent / "scripts" / "admin-setup.mjs"
CODE = re.compile(r"^[a-km-np-z2-9]{4}-[a-km-np-z2-9]{4}$")

pytestmark = pytest.mark.skipif(NODE is None, reason="node not on PATH")


def run_setup(password):
    env = {**os.environ, "ADMIN_SETUP_PASSWORD": password}
    return subprocess.run(
        [NODE, str(SCRIPT), "--json"], env=env, capture_output=True, text=True, timeout=60
    )


def test_setup_output_verifies():
    result = run_setup("setup-pass-1234")
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    env, recovery, secret = out["env"], out["recovery"], out["secret"]

    assert set(env) == {
        "ADMIN_PASSWORD_HASH", "ADMIN_TOTP_SECRET", "ADMIN_RECOVERY_HASHES", "ADMIN_SESSION_KEY",
    }
    assert verify_password("setup-pass-1234", env["ADMIN_PASSWORD_HASH"])
    assert not verify_password("setup-pass-1235", env["ADMIN_PASSWORD_HASH"])
    assert env["ADMIN_PASSWORD_HASH"].startswith("scrypt$16384$8$1$")

    assert len(recovery) == 10
    assert len(set(recovery)) == 10
    assert all(CODE.match(c) for c in recovery)
    assert [recovery_hash(c) for c in recovery] == env["ADMIN_RECOVERY_HASHES"].split(",")

    assert secret == env["ADMIN_TOTP_SECRET"]
    assert len(secret) == 32
    assert re.fullmatch(r"[A-Z2-7]{32}", secret)
    now = time.time()
    assert matching_step(env["ADMIN_TOTP_SECRET"], totp(secret, int(now) // 30), now) is not None

    assert len(env["ADMIN_SESSION_KEY"]) >= 43
    assert re.fullmatch(r"[A-Za-z0-9_-]+", env["ADMIN_SESSION_KEY"])


def test_two_runs_differ():
    a = json.loads(run_setup("setup-pass-1234").stdout)
    b = json.loads(run_setup("setup-pass-1234").stdout)
    for name in a["env"]:
        assert a["env"][name] != b["env"][name]


def test_short_password_rejected():
    result = run_setup("eleven-char")
    assert len("eleven-char") == 11
    assert result.returncode != 0
    assert result.stdout == ""
    assert "at least 12 characters" in result.stderr
