"""Connection pool + row mapping.

snake_case (Postgres) -> camelCase (the JS client) happens HERE, at one boundary,
rather than being scattered through app.js. The site's existing coercion functions
then treat the result as untrusted anyway.
"""
import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool: ConnectionPool | None = None


def dsn() -> str:
    """Prefer Railway's internal URL; fall back to an explicit override.

    On Railway, DATABASE_URL is injected via a service reference and points at
    postgres.railway.internal — no public exposure. Locally, SISWASPEC_DSN can
    point at the TCP proxy.
    """
    url = os.environ.get('SISWASPEC_DSN') or os.environ.get('DATABASE_URL')
    if not url:
        raise RuntimeError('neither SISWASPEC_DSN nor DATABASE_URL is set')
    return url


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            dsn(),
            min_size=1,
            max_size=5,          # Railway hobby Postgres has a modest cap
            timeout=10,
            # No prepared statements: their plans break ("cached plan must not
            # change result type") when a migration adds a column to a table
            # the running API reads with select *.
            kwargs={'row_factory': dict_row, 'prepare_threshold': None},
            open=True,
        )
    return _pool


def submission_out(r: dict) -> dict:
    return {
        'id': r['id'],
        'name': r['name'],
        'university': r['university'],
        'course': r['course'],
        'courseCategory': r['course_category'],
        'laptopBrand': r['laptop_brand'],
        'laptopModel': r['laptop_model'],
        'cpu': r['cpu'],
        'gpu': r['gpu'],
        'ramGb': r['ram_gb'],
        'storageGb': r['storage_gb'],
        'priceRm': r['price_rm'],
        'rating': r['rating'],
        'reviewText': r['review_text'],
        'helpfulCount': r['helpful_count'],
        'isSeed': r['is_seed'],
        'createdAt': r['created_at'],
        'hasPhoto': r.get('has_photo', False),
    }


def answer_out(r: dict) -> dict:
    return {
        'id': r['id'],
        'answerBody': r['body'],
        'answeredBy': r['answered_by'],
        'createdAt': r['created_at'],
    }


def question_out(r: dict, answers: list[dict]) -> dict:
    return {
        'id': r['id'],
        'questionTitle': r['question_title'],
        'questionBody': r['question_body'],
        'askedBy': r['asked_by'],
        'courseTag': r['course_tag'],
        'isSeed': r['is_seed'],
        'createdAt': r['created_at'],
        'answers': answers,
    }


def tip_out(r: dict) -> dict:
    return {
        'id': r['id'],
        'title': r['title'],
        'content': r['content'],
        'category': r['category'],
        'icon': r['icon'],
    }


def requirement_out(r: dict) -> dict:
    return {
        'category': r['category'],
        'minRamGb': r['min_ram_gb'],
        'needsDiscreteGpu': r['needs_discrete_gpu'],
        'minStorageGb': r['min_storage_gb'],
        'description': r['description'],
        # v2 columns. .get() keeps this working against a database where the
        # migration hasn't run yet: the old fields are served unchanged and the
        # new ones come back empty rather than raising KeyError.
        'typicalSoftware': list(r.get('typical_software') or []),
        'supportedOs': list(r.get('supported_os') or []),
        'sourceUrls': list(r.get('source_urls') or []),
    }
