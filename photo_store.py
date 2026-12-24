"""The private Railway bucket that holds review photos (S3-compatible).

Photos are off until all five PHOTO_* variables are set; they are read on
every call, so clearing one switches photos off without a deploy.
"""
import os
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

ENV_NAMES = ('PHOTO_BUCKET', 'PHOTO_ENDPOINT', 'PHOTO_REGION',
             'PHOTO_ACCESS_KEY_ID', 'PHOTO_SECRET_ACCESS_KEY')
LINK_SECONDS = 600


class StoreDown(Exception):
    """The bucket refused or could not be reached."""


def enabled() -> bool:
    return all(os.environ.get(name) for name in ENV_NAMES)


def _client():
    return _build(*(os.environ[name] for name in ENV_NAMES[1:]))


# Building a client takes about 45 ms and a page signs many links. A client is
# safe to share between threads; a changed setting builds a new one.
@lru_cache(maxsize=1)
def _build(endpoint: str, region: str, key_id: str, secret: str):
    return boto3.session.Session().client(
        's3', endpoint_url=endpoint, region_name=region,
        aws_access_key_id=key_id, aws_secret_access_key=secret,
        config=Config(
            signature_version='s3v4',
            s3={'addressing_style': 'virtual'},
            connect_timeout=5, read_timeout=15,
            retries={'total_max_attempts': 2},
            # Newer AWS-only checksums are not needed by an S3-compatible store.
            request_checksum_calculation='when_required',
            response_checksum_validation='when_required',
        ))


def put(key: str, data: bytes) -> None:
    try:
        _client().put_object(Bucket=os.environ['PHOTO_BUCKET'], Key=key, Body=data,
                             ContentType='image/webp')
    except (BotoCoreError, ClientError) as exc:
        raise StoreDown('put failed') from exc


def delete(keys: list[str]) -> None:
    """Delete every key; a key that is already gone is not an error."""
    try:
        client = _client()
        for key in keys:
            client.delete_object(Bucket=os.environ['PHOTO_BUCKET'], Key=key)
    except (BotoCoreError, ClientError) as exc:
        raise StoreDown('delete failed') from exc


def signed_url(key: str) -> str:
    """A link to one private file that stops working after LINK_SECONDS."""
    return _client().generate_presigned_url(
        'get_object', Params={'Bucket': os.environ['PHOTO_BUCKET'], 'Key': key},
        ExpiresIn=LINK_SECONDS)
