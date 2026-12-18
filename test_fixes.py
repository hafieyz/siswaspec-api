"""Tests for the one-time SQL fixes in migrations/. Run through
dev/test-local.sh only: it needs SISWASPEC_DSN (the throwaway database) and
refuses to run without it, so it can never touch production."""
import os
from pathlib import Path

import psycopg
import pytest

UPTM_FIX = Path(__file__).parent / 'migrations' / '2026-12-18_uptm_university_names.sql'
SPELLINGS = ['Universiti polytech malaysia', 'University Poly-Tech Malaysia UPTM',
             'Universiti Poly Tech Malaysia', 'UNIVERSITI POLY-TECH MALAYSIA', 'UPTM',
             'University Poly-Tech Malaysia']
COLS = ('insert into laptop_submissions (id, name, university, course, course_category, '
        'laptop_brand, laptop_model, ram_gb, storage_gb, price_rm, rating, review_text, '
        "status, is_seed) values (%s, 'Aina', %s, 'CS', 'CS', 'Acer', 'Swift', 16, 512, "
        "3000, 4, 'Bagus.', %s, %s)")


@pytest.fixture
def conn():
    dsn = os.environ.get('SISWASPEC_DSN')
    if not dsn:
        pytest.fail('SISWASPEC_DSN is not set: run dev/test-local.sh')
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("delete from laptop_submissions where id like 'fix-test-%'")
        yield c
        c.execute("delete from laptop_submissions where id like 'fix-test-%'")


def university(c, id_):
    return c.execute('select university from laptop_submissions where id = %s', (id_,)).fetchone()[0]


def test_uptm_fix_merges_the_six_spellings_only(conn):
    rows = [(f'fix-test-{i}', s, 'approved' if i % 2 else 'pending', False) for i, s in enumerate(SPELLINGS)]
    rows += [('fix-test-um', 'Universiti Malaya', 'approved', False),
             ('fix-test-seed', 'UPTM', 'approved', True),
             ('fix-test-near', 'Universiti Poly-Tech Malaysia ', 'approved', False)]
    for r in rows:
        conn.execute(COLS, r)
    conn.execute(UPTM_FIX.read_text())
    for i in range(len(SPELLINGS)):
        assert university(conn, f'fix-test-{i}') == 'Universiti Poly-Tech Malaysia'
    assert university(conn, 'fix-test-um') == 'Universiti Malaya'
    assert university(conn, 'fix-test-seed') == 'UPTM'  # seed rows are never touched
    assert university(conn, 'fix-test-near') == 'Universiti Poly-Tech Malaysia '  # exact list only
