"""S3-compatible object storage backend for production."""

import logging
import os
from contextlib import contextmanager
from pathlib import Path

from core.foundation.infra.exceptions import StorageError
from core.workspace.files.constants import READ_CHUNK_BYTES
from core.workspace.files.storage.protocol import StorageBackend
from core.workspace.files.storage.s3_directory import S3DirectoryOperations, is_not_found

logger = logging.getLogger(__name__)

# Connections kept open per process. Request threads and parallel transfers share the one
# client; beyond botocore's default of 10 every extra request would open a new connection.
_POOL_CONNECTIONS = 50


class S3StorageBackend(S3DirectoryOperations, StorageBackend):
    """S3-compatible object storage backend for production."""

    def __init__(self, *, config_prefix: str = "S3"):
        try:
            import boto3
            from botocore.config import Config
            from botocore.exceptions import ClientError

            self.ClientError = ClientError

            self.bucket = os.getenv(f"{config_prefix}_BUCKET")
            if not self.bucket:
                raise ValueError(f"{config_prefix}_BUCKET environment variable is required")

            endpoint_url = os.getenv(f"{config_prefix}_ENDPOINT")
            region_name = os.getenv(f"{config_prefix}_REGION", "us-east-1")
            access_key = os.getenv(f"{config_prefix}_ACCESS_KEY")
            secret_key = os.getenv(f"{config_prefix}_SECRET_KEY")

            self.cdn_domain = os.getenv(f"{config_prefix}_CDN_DOMAIN")
            self.presigned_url_expiry = int(os.getenv(f"{config_prefix}_PRESIGNED_URL_EXPIRY", "900"))

            config = Config(
                signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"},
                max_pool_connections=_POOL_CONNECTIONS,
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                s3={"addressing_style": "path" if config_prefix == "S3" else "virtual",
                    "payload_signing_enabled": False},
            )

            session_kwargs = {'region_name': region_name, 'config': config}
            if endpoint_url:
                session_kwargs['endpoint_url'] = endpoint_url
            if access_key and secret_key:
                session_kwargs['aws_access_key_id'] = access_key
                session_kwargs['aws_secret_access_key'] = secret_key

            self.s3_client = boto3.client('s3', **session_kwargs)
            logger.info(f"S3StorageBackend initialized with bucket: {self.bucket}")

        except ImportError:
            raise ImportError("boto3 is required for S3StorageBackend. Install with: pip install boto3")
        except Exception as e:
            logger.error(f"Failed to initialize S3 storage backend: {e}")
            raise StorageError(operation="init", error=str(e))

    @contextmanager
    def _errors(self, operation: str, failure: str, during: str, *, missing: tuple[str, str] | None = None):
        """Log a failed call and raise it as StorageError.

        ``missing`` is (error code, storage key): that code means the object does not exist,
        which is reported without an error log.
        """
        try:
            yield
        except self.ClientError as e:
            if missing and e.response['Error']['Code'] == missing[0]:
                raise StorageError(operation=operation, error=f"File not found in S3: {missing[1]}")
            logger.error(f"S3 ClientError during {during}: {e}")
            raise StorageError(operation=operation, error=str(e))
        except Exception as e:
            logger.error(f"{failure}: {e}")
            raise StorageError(operation=operation, error=str(e))

    def upload(self, file_path: str, storage_key: str) -> str:
        with self._errors("upload", "Failed to upload file to S3", "upload"):
            source = Path(file_path)
            if not source.exists():
                raise StorageError(operation="upload", error=f"Source file not found: {file_path}")
            self.s3_client.upload_file(str(source), self.bucket, storage_key)
            logger.info(f"File uploaded to S3: {storage_key}")
            return f"s3://{self.bucket}/{storage_key}"

    def upload_bytes(self, content: bytes, storage_key: str) -> str:
        with self._errors("upload", "Failed to upload bytes to S3", "upload"):
            self.s3_client.put_object(Bucket=self.bucket, Key=storage_key, Body=content)
            logger.info(f"Bytes uploaded to S3: {storage_key}")
            return f"s3://{self.bucket}/{storage_key}"

    def download(self, storage_key: str, local_path: str) -> None:
        with self._errors("download", "Failed to download file from S3", "download", missing=("404", storage_key)):
            destination = Path(local_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            self.s3_client.download_file(self.bucket, storage_key, str(destination))
            logger.info(f"File downloaded from S3: {storage_key}")

    def download_bytes(self, storage_key: str) -> bytes:
        with self._errors(
            "download", "Failed to download bytes from S3", "download", missing=("NoSuchKey", storage_key)
        ):
            response = self.s3_client.get_object(Bucket=self.bucket, Key=storage_key)
            content = response['Body'].read()
            logger.info(f"Bytes downloaded from S3: {storage_key}")
            return content

    def open_range(self, storage_key: str, start: int, end: int):
        with self._errors("download", "Failed to open S3 object", "download", missing=("NoSuchKey", storage_key)):
            body = self.s3_client.get_object(
                Bucket=self.bucket, Key=storage_key, Range=f"bytes={start}-{end}",
            )["Body"]

        def chunks():
            try:
                yield from body.iter_chunks(READ_CHUNK_BYTES)
            finally:
                body.close()  # an unfinished read must not go back to the connection pool

        return chunks()

    def generate_presigned_url(self, storage_key: str, expires_in: int = 900) -> str:
        with self._errors(
            "generate_presigned_url", "Failed to generate presigned URL", "presigned URL generation"
        ):
            expiry = expires_in if expires_in != 900 else self.presigned_url_expiry
            url = self.s3_client.generate_presigned_url(
                'get_object', Params={'Bucket': self.bucket, 'Key': storage_key}, ExpiresIn=expiry,
            )
            if self.cdn_domain:
                import urllib.parse
                parsed = urllib.parse.urlparse(url)
                url = f"https://{self.cdn_domain}{parsed.path}?{parsed.query}"
            logger.info(f"Presigned URL generated for: {storage_key}")
            return url

    def delete(self, storage_key: str) -> None:
        with self._errors("delete", "Failed to delete file from S3", "delete"):
            self.s3_client.delete_object(Bucket=self.bucket, Key=storage_key)
            logger.info(f"File deleted from S3: {storage_key}")

    def exists(self, storage_key: str) -> bool:
        try:
            self.s3_client.head_object(Bucket=self.bucket, Key=storage_key)
            return True
        except Exception as exc:
            if isinstance(exc, self.ClientError) and is_not_found(exc):
                return False
            raise StorageError(operation="exists", error=type(exc).__name__) from exc
