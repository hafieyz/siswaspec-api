"""Admin state in Postgres: login lockout, used codes, action log.

Every function is a single atomic statement (or one transaction), so
concurrent requests cannot double-count failures or reuse a code. Times are
unix seconds (float) in and out; the database stores timestamptz.
"""
import db

MAX_FAILURES = 5
LOCK_SECONDS = 900
DETAIL_MAX = 200


def locked_until(now: float) -> float | None:
    with db.pool().connection() as conn:
        row = conn.execute(
            'select extract(epoch from locked_until)::float8 as t '
            'from admin_state where id = 1 and locked_until > to_timestamp(%s)',
            (now,),
        ).fetchone()
    return row['t'] if row else None


def record_failure(now: float) -> int:
    """Count one failed login; the 5th locks for 15 minutes and resets the count.

    Returns the count after this failure (5 when it triggered the lock).
    """
    with db.pool().connection() as conn:
        # The row lock taken by this update is held to commit, so concurrent
        # callers serialise and each sees a distinct count.
        n = conn.execute(
            'update admin_state set failures = failures + 1 where id = 1 '
            'returning failures'
        ).fetchone()['failures']
        if n >= MAX_FAILURES:
            conn.execute(
                'update admin_state set failures = 0, '
                'locked_until = to_timestamp(%s) where id = 1',
                (now + LOCK_SECONDS,),
            )
    return n


def record_success() -> None:
    with db.pool().connection() as conn:
        conn.execute('update admin_state set failures = 0 where id = 1')


def claim_step(step: int) -> bool:
    """True (and remembered) only if step is newer than every step used before."""
    with db.pool().connection() as conn:
        cur = conn.execute(
            'update admin_state set last_step = %s where id = 1 and last_step < %s',
            (step, step),
        )
        return cur.rowcount == 1


def claim_recovery(hash_hex: str) -> bool:
    with db.pool().connection() as conn:
        cur = conn.execute(
            'insert into admin_used_recovery (hash) values (%s) '
            'on conflict do nothing',
            (hash_hex,),
        )
        return cur.rowcount == 1


def log(action: str, ok: bool, kind: str | None = None, post_id: str | None = None,
        detail: str = '', ip_hash: str = '') -> None:
    with db.pool().connection() as conn:
        conn.execute(
            'insert into admin_log (action, ok, kind, post_id, detail, ip_hash) '
            'values (%s, %s, %s, %s, %s, %s)',
            (action, ok, kind, post_id, (detail or '')[:DETAIL_MAX], ip_hash),
        )


def recent_log(limit: int = 100) -> list[dict]:
    with db.pool().connection() as conn:
        rows = conn.execute(
            'select at, action, ok, kind, post_id, detail from admin_log '
            'order by at desc, id desc limit %s',
            (limit,),
        ).fetchall()
    return [
        {'at': r['at'], 'action': r['action'], 'ok': r['ok'], 'kind': r['kind'],
         'postId': r['post_id'], 'detail': r['detail']}
        for r in rows
    ]
