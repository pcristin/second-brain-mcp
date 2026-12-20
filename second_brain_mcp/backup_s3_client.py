"""Explicit credential and TLS configuration for the optional S3 delivery SDK."""
import json
import os
from pathlib import Path
import stat

from .backup_export import _directory, _regular_file, _unique_object
from .runtime_config import https_origin

ENDPOINT = os.environ.get("SECOND_BRAIN_S3_ENDPOINT", "")
REGION = os.environ.get("SECOND_BRAIN_S3_REGION", "")


def check_storage_settings(endpoint, region):
    if (not region or endpoint != ENDPOINT or region != REGION
            or https_origin(endpoint) != endpoint):
        raise ValueError("configure the trusted S3 HTTPS endpoint and region")


def load_credentials(path):
    """Read only a private, owner-controlled JSON file; never use SDK discovery."""
    path = Path(path).absolute()
    with _directory(path.parent) as directory, _regular_file(directory, path.name) as handle:
        info = os.fstat(handle.fileno())
        if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1):
            raise ValueError('credentials require owner-only mode 0600')
        raw = handle.read(16385)
    if len(raw) > 16384:
        raise ValueError('credential file exceeds limit')
    credentials = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(credentials, dict) or set(credentials) != {'access_key_id', 'secret_access_key'}:
        raise ValueError('invalid credential fields')
    if any(not isinstance(value, str) or not 1 <= len(value) <= 4096
           or any(ord(char) < 33 or ord(char) > 126 for char in value)
           for value in credentials.values()):
        raise ValueError('invalid credential value')
    return credentials


def create_s3_client(credentials_path, *, endpoint=ENDPOINT, region=REGION):
    """Import boto3 only in the isolated uploader runtime, with no discovery fallback."""
    check_storage_settings(endpoint, region)
    credentials = load_credentials(credentials_path)
    import boto3
    from botocore.config import Config
    session = boto3.session.Session(aws_access_key_id=credentials['access_key_id'],
                                    aws_secret_access_key=credentials['secret_access_key'],
                                    region_name=region)
    return session.client('s3', endpoint_url=endpoint, verify=True,
                          config=Config(signature_version='s3v4', connect_timeout=10,
                                        read_timeout=60, retries={'mode': 'standard', 'max_attempts': 3},
                                        s3={'addressing_style': 'path'},
                                        request_checksum_calculation='when_required',
                                        response_checksum_validation='when_required'))
