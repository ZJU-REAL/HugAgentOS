"""S3 directory operations shared by S3-compatible services."""
from core.workspace.files.storage.entries import DirectoryPage, StorageEntry, entries_below, page_limit, require_empty, validate_key

def error_code(exc) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code"))

def is_not_found(exc) -> bool:
    return error_code(exc) in ("404", "NoSuchKey", "NotFound")

def is_precondition_failed(exc) -> bool:
    status = getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
    return error_code(exc) in ("412", "PreconditionFailed", "ConditionalRequestConflict") \
        or status in (409, 412)

class S3DirectoryOperations:
    def list_directory(self, prefix, *, cursor=None, limit=200):
        prefix = validate_key(prefix, directory=True)
        args = dict(Bucket=self.bucket, Prefix=prefix, Delimiter="/", MaxKeys=page_limit(limit))
        if cursor:
            args["ContinuationToken"] = cursor
        result = self.s3_client.list_objects_v2(**args)
        entries = [
            StorageEntry(item["Prefix"][len(prefix):].rstrip("/"), item["Prefix"], True)
            for item in result.get("CommonPrefixes", [])
        ]
        for item in result.get("Contents", []):
            key = item["Key"]
            if key == prefix:
                continue
            entries.append(StorageEntry(key[len(prefix):], key, False, item["Size"],
                item.get("LastModified"), item.get("ETag")))
        return DirectoryPage(tuple(sorted(entries, key=lambda e: (not e.is_directory, e.name))),
            result.get("NextContinuationToken") if result.get("IsTruncated") else None)

    flat_listing = True

    def list_tree(self, prefix):
        prefix = validate_key(prefix, directory=True)
        args, seen = dict(Bucket=self.bucket, Prefix=prefix, MaxKeys=1000), set()
        while True:
            result = self.s3_client.list_objects_v2(**args)
            yield entries_below(prefix, (
                StorageEntry(item["Key"].rsplit("/", 1)[-1], item["Key"], False, item["Size"],
                    item.get("LastModified"), item.get("ETag"))
                for item in result.get("Contents", [])
            ), seen)
            if not result.get("IsTruncated"):
                return
            args["ContinuationToken"] = result["NextContinuationToken"]

    def stat_object(self, key):
        key = validate_key(key, directory=key.endswith("/"))
        try:
            result = self.s3_client.head_object(Bucket=self.bucket, Key=key)
        except self.ClientError as exc:
            if is_not_found(exc):
                return None
            raise
        return StorageEntry(key.rstrip("/").rsplit("/", 1)[-1], key, key.endswith("/"),
            result["ContentLength"], result.get("LastModified"), result.get("ETag"),
            result.get("VersionId"))

    def make_directory(self, prefix):
        self.s3_client.put_object(Bucket=self.bucket,
            Key=validate_key(prefix, directory=True), Body=b"")

    def copy_object(self, source, destination):
        self.s3_client.copy(
            {"Bucket": self.bucket, "Key": validate_key(source)},
            self.bucket, validate_key(destination),
        )

    def list_keys(self, prefix):
        """Every object key under ``prefix``, without directory markers."""
        keys, args = [], dict(Bucket=self.bucket, Prefix=prefix)
        while True:
            result = self.s3_client.list_objects_v2(**args)
            keys.extend(item["Key"] for item in result.get("Contents", []) if not item["Key"].endswith("/"))
            if not result.get("IsTruncated"):
                return keys
            args["ContinuationToken"] = result["NextContinuationToken"]

    def remove_directory(self, prefix):
        prefix = validate_key(prefix, directory=True)
        require_empty(self, prefix)
        self.s3_client.delete_object(Bucket=self.bucket, Key=prefix)
