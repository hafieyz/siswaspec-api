"""A key for the owner's assistant (OpenBot). One at a time for each door; the
database keeps only its SHA-256."""
import hashlib
import secrets

import db


class BotKey:
    def __init__(self, table: str, prefix: str):
        self.table, self.prefix = table, prefix  # from our own code only, never from a request

    @staticmethod
    def _hash(key: str) -> str:
        return hashlib.sha256(key.encode('utf-8', 'surrogatepass')).hexdigest()

    def create(self) -> str:
        """A new key, in place of any older one. This is the only time it is seen."""
        key = self.prefix + secrets.token_urlsafe(32)
        with db.pool().connection() as conn:
            conn.execute(
                f'insert into {self.table} (id, key_hash) values (1, %s) on conflict (id) do update '
                'set key_hash = excluded.key_hash, created_at = now(), last_used_at = null',
                (self._hash(key),))
        return key

    def revoke(self) -> bool:
        with db.pool().connection() as conn:
            return conn.execute(f'delete from {self.table}').rowcount == 1

    def state(self) -> dict | None:
        with db.pool().connection() as conn:
            return conn.execute(f'select created_at, last_used_at from {self.table}').fetchone()

    def use(self, authorization: str | None) -> bool:
        """True for the current key, and remembers when it was used."""
        scheme, _, key = (authorization or '').partition(' ')
        with db.pool().connection() as conn:
            # Looked up by hash, so the time taken says nothing about the key.
            return conn.execute(
                f'update {self.table} set last_used_at = now() where key_hash = %s returning 1',
                (self._hash(key) if scheme.lower() == 'bearer' else '',)).fetchone() is not None
