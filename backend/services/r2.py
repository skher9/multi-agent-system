"""Cloudflare R2 file storage (uploaded PRDs).

R2 speaks the S3 API, so we use boto3, AWS's S3 library, pointed at Cloudflare.
Postgres stores only a file's key (its name in the bucket), never the file itself.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

import boto3
from botocore.config import Config

if TYPE_CHECKING:  # type stubs are a dev dependency, used only by pyright
    from mypy_boto3_s3 import S3Client


@dataclass(frozen=True)
class R2Credentials:
    account_id: str
    access_key_id: str
    secret_access_key: str
    bucket: str


class R2Storage:
    def __init__(self, creds: R2Credentials, endpoint_url: str | None = None) -> None:
        self.bucket = creds.bucket
        # From a Session of its own: boto3's default session isn't safe to share across
        # threads. A client is (AWS docs), so build one and reuse it (health_checks caches).
        self._s3: S3Client = boto3.session.Session().client(
            "s3",
            # Per Cloudflare's docs: account endpoint, region "auto".
            # endpoint_url is overridable only so tests can use a fake S3.
            endpoint_url=endpoint_url or f"https://{creds.account_id}.r2.cloudflarestorage.com",
            region_name="auto",
            aws_access_key_id=creds.access_key_id,
            aws_secret_access_key=creds.secret_access_key,
            config=Config(
                connect_timeout=3,
                read_timeout=10,
                retries={"max_attempts": 2},
                signature_version="s3v4",  # what R2's presigned URLs accept
            ),
        )

    def upload(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self._s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def download(self, key: str) -> bytes:
        return self._s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def exists(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.bucket, Key=key)
        except self._s3.exceptions.ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return True

    def presigned_get(
        self, key: str, *, seconds: int, content_type: str, filename: str
    ) -> str:
        """A link that downloads the file straight from R2 for `seconds`, with these
        headers on the response. R2 answers Range requests itself."""
        return self._s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": f'inline; filename="{filename}"',
            },
            ExpiresIn=seconds,
        )

    def delete(self, key: str) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=key)

    def ping(self) -> None:
        """Raise if the bucket is unreachable or the token can't access it."""
        self._s3.head_bucket(Bucket=self.bucket)
