import io
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

import app.dependencies as deps
from app.integrations.storage.file_storage import (LocalFileStorage, S3FileStorage, copy_files, make_key,
                                                   pdf_cors_rule, sha256_of)

PDF = b"%PDF-1.7\nfake pdf bytes\n%%EOF"


def test_make_key_layout():
    sha = sha256_of(PDF)
    assert make_key(sha, ".PDF") == f"{sha[:2]}/{sha[2:4]}/{sha}.pdf"


async def test_save_read_exists_delete(tmp_path):
    storage = LocalFileStorage(tmp_path)
    key = make_key(sha256_of(PDF), "pdf")
    assert not await storage.exists(key)
    await storage.save(key, PDF)
    assert await storage.exists(key)
    assert await storage.read(key) == PDF
    assert (tmp_path / key).is_file()
    assert not list(tmp_path.rglob("*.tmp"))          # no leftover temp files
    await storage.delete(key)
    assert not await storage.exists(key)
    await storage.delete(key)                          # deleting twice is fine


async def test_same_file_stored_once(tmp_path):
    storage = LocalFileStorage(tmp_path)
    key = make_key(sha256_of(PDF), "pdf")
    await storage.save(key, PDF)
    await storage.save(key, PDF)
    assert len(list(tmp_path.rglob("*.pdf"))) == 1


@pytest.mark.parametrize("bad_key", ["../../etc/passwd", "a/b/c.pdf", "/etc/passwd",
                                     "3f/a9/" + "0" * 64 + ".pdf/../../x", "3F/A9/" + "A" * 64 + ".pdf"])
async def test_rejects_keys_not_made_by_make_key(tmp_path, bad_key):
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(ValueError):
        await storage.save(bad_key, PDF)
    with pytest.raises(ValueError):
        await storage.read(bad_key)


# --- S3FileStorage: a fake boto3 client (same 4 methods, raises the same ClientError as the real one) ---

def _client_error(code: str, status: int, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}, "ResponseMetadata": {"HTTPStatusCode": status}},
                       operation)


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.puts = 0
        self.down = False                                 # True: every call fails like a network outage

    def _net(self):
        if self.down:
            raise EndpointConnectionError(endpoint_url="https://s3.example")

    def put_object(self, *, Bucket, Key, Body):
        self._net()
        self.puts += 1
        self.objects[(Bucket, Key)] = bytes(Body)
        return {}

    def get_object(self, *, Bucket, Key):
        self._net()
        if (Bucket, Key) not in self.objects:
            raise _client_error("NoSuchKey", 404, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def head_object(self, *, Bucket, Key):
        self._net()
        if (Bucket, Key) not in self.objects:
            raise _client_error("404", 404, "HeadObject")     # HEAD has no body: only the status code
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket, Key):
        self._net()
        self.objects.pop((Bucket, Key), None)
        return {}


async def test_s3_save_read_exists_delete():
    client = FakeS3Client()
    storage = S3FileStorage(client, "bucket")
    key = make_key(sha256_of(PDF), "pdf")
    assert not await storage.exists(key)
    await storage.save(key, PDF)
    assert await storage.exists(key)
    assert await storage.read(key) == PDF
    assert ("bucket", key) in client.objects
    await storage.delete(key)
    assert not await storage.exists(key)
    await storage.delete(key)                          # deleting twice is fine


async def test_s3_same_file_uploaded_once():
    client = FakeS3Client()
    storage = S3FileStorage(client, "bucket")
    key = make_key(sha256_of(PDF), "pdf")
    await storage.save(key, PDF)
    await storage.save(key, PDF)
    assert client.puts == 1                            # no second upload (and no second version in the bucket)


async def test_s3_missing_file_is_file_not_found():
    """Callers (PDF viewer, extraction) already catch FileNotFoundError for a missing local file."""
    storage = S3FileStorage(FakeS3Client(), "bucket")
    with pytest.raises(FileNotFoundError):
        await storage.read(make_key(sha256_of(PDF), "pdf"))


async def test_s3_outage_is_os_error():
    client = FakeS3Client()
    client.down = True
    storage = S3FileStorage(client, "bucket")
    key = make_key(sha256_of(PDF), "pdf")
    for call in (storage.read(key), storage.exists(key), storage.save(key, PDF), storage.delete(key)):
        with pytest.raises(OSError) as raised:
            await call
        assert not isinstance(raised.value, FileNotFoundError)   # an outage is not "the file is gone"


@pytest.mark.parametrize("bad_key", ["../../etc/passwd", "a/b/c.pdf", "3F/A9/" + "A" * 64 + ".pdf"])
async def test_s3_rejects_keys_not_made_by_make_key(bad_key):
    client = FakeS3Client()
    storage = S3FileStorage(client, "bucket")
    for call in (storage.save(bad_key, PDF), storage.read(bad_key), storage.exists(bad_key),
                 storage.delete(bad_key), storage.direct_url(bad_key, expires_s=60, content_type="application/pdf",
                                                             content_disposition="inline")):
        with pytest.raises(ValueError):
            await call
    assert client.objects == {}


# --- direct links (the PDF viewer loads a file straight from the bucket) ---

def _real_boto3_client():
    """A real boto3 client with made-up keys: presigning is done on this machine, so no network is needed."""
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url="https://s3.us-east-005.backblazeb2.com", region_name="us-east-005",
                        aws_access_key_id="KEYID", aws_secret_access_key="SECRET",
                        config=Config(signature_version="s3v4"))


async def test_s3_direct_url_is_a_short_lived_signed_get_with_our_headers():
    storage = S3FileStorage(_real_boto3_client(), "bucket")
    key = make_key(sha256_of(PDF), "pdf")
    url = await storage.direct_url(key, expires_s=300, content_type="application/pdf",
                                   content_disposition='attachment; filename="my paper.pdf"')
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.path.endswith(f"/bucket/{key}")
    assert query["X-Amz-Expires"] == ["300"] and "X-Amz-Signature" in query
    assert query["response-content-type"] == ["application/pdf"]
    assert query["response-content-disposition"] == ['attachment; filename="my paper.pdf"']
    assert "SECRET" not in url                         # the secret signs the link; it is never in it


async def test_s3_direct_url_failure_is_os_error():
    class NoCredentials(FakeS3Client):
        def generate_presigned_url(self, *args, **kwargs):
            raise RuntimeError("no credentials")

    with pytest.raises(OSError):
        await S3FileStorage(NoCredentials(), "bucket").direct_url(
            make_key(sha256_of(PDF), "pdf"), expires_s=60, content_type="application/pdf", content_disposition="inline")


async def test_local_storage_has_no_direct_url(tmp_path):
    url = await LocalFileStorage(tmp_path).direct_url(make_key(sha256_of(PDF), "pdf"), expires_s=60,
                                                      content_type="application/pdf", content_disposition="inline")
    assert url is None


def test_pdf_cors_rule_is_read_only_for_the_given_origins():
    rule = pdf_cors_rule(["http://localhost:5173/", "https://trace.example.org", "http://localhost:5173"])
    assert rule["AllowedOrigins"] == ["http://localhost:5173", "https://trace.example.org"]   # cleaned, no repeats
    assert rule["AllowedMethods"] == ["GET", "HEAD"]
    assert "Content-Range" in rule["ExposeHeaders"] and "range" in rule["AllowedHeaders"]


@pytest.mark.parametrize("origins", [[], ["*"], ["trace.example.org"], ["https://trace.example.org/app"]])
def test_pdf_cors_rule_rejects_anything_but_plain_origins(origins):
    with pytest.raises(ValueError):
        pdf_cors_rule(origins)


async def test_copy_files_copies_only_missing_and_is_safe_to_rerun(tmp_path):
    local = LocalFileStorage(tmp_path)
    files = [PDF, b"<article>xml</article>", b"%PDF-1.4 another"]
    keys = [make_key(sha256_of(data), "xml" if data.startswith(b"<") else "pdf") for data in files]
    for key, data in zip(keys, files):
        await local.save(key, data)
    (tmp_path / "notes.txt").write_text("not a stored file")     # skipped: not a make_key() name
    client = FakeS3Client()
    bucket = S3FileStorage(client, "bucket")
    await bucket.save(keys[0], files[0])                        # already in the bucket

    dry = await copy_files(local, bucket, dry_run=True)
    assert len(dry.copied) == 2 and dry.already_there == 1 and len(client.objects) == 1

    report = await copy_files(local, bucket)
    assert sorted(report.copied) == sorted(keys[1:]) and report.already_there == 1 and not report.failed
    assert report.copied_bytes == len(files[1]) + len(files[2])
    for key, data in zip(keys, files):
        assert await bucket.read(key) == data
    assert await local.exists(keys[1])                          # nothing deleted locally

    again = await copy_files(local, bucket)
    assert again.copied == [] and again.already_there == 3


async def test_copy_files_reports_failures_instead_of_stopping(tmp_path):
    local = LocalFileStorage(tmp_path)
    key = make_key(sha256_of(PDF), "pdf")
    await local.save(key, PDF)
    client = FakeS3Client()
    client.down = True
    report = await copy_files(local, S3FileStorage(client, "bucket"))
    assert report.copied == [] and [k for k, _ in report.failed] == [key]


def test_get_file_storage_follows_storage_backend(monkeypatch, tmp_path):
    local = SimpleNamespace(storage_backend="local", files_dir=str(tmp_path))
    monkeypatch.setattr(deps, "get_settings", lambda: local)
    assert isinstance(deps.get_file_storage(), LocalFileStorage)

    s3 = SimpleNamespace(storage_backend="s3", files_dir=str(tmp_path), s3_bucket="bucket")
    monkeypatch.setattr(deps, "get_settings", lambda: s3)
    monkeypatch.setattr(deps, "get_s3_client", lambda: FakeS3Client())
    storage = deps.get_file_storage()
    assert isinstance(storage, S3FileStorage) and storage.bucket == "bucket"


def test_s3_client_needs_its_settings(monkeypatch):
    settings = SimpleNamespace(s3_bucket="bucket", s3_access_key_id=None, s3_secret_access_key=None,
                               s3_endpoint_url=None, s3_region=None)
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    deps.get_s3_client.cache_clear()
    with pytest.raises(RuntimeError, match="S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY"):
        deps.get_s3_client()
    deps.get_s3_client.cache_clear()
