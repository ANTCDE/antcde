"""Tests for the streaming multipart/form-data body (api/multipart.py)."""

import email.parser
import email.policy
import http.server
import threading

import pytest
import requests
from urllib3.filepost import encode_multipart_formdata

from antcde.api.multipart import CHUNK, MultipartBody, content_type_of
from antcde.core.errors import ConfigError, UsageError


def parse(body: bytes, content_type: str):
    """(name, filename, content type, payload) per part, as a server would see them."""
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
    assert message.is_multipart()
    return [(p.get_param("name", header="content-disposition"), p.get_filename(),
             p.get("Content-Type"), p.get_payload(decode=True)) for p in message.get_payload()]


@pytest.fixture
def files(tmp_path):
    a = tmp_path / "kaart.pdf"
    a.write_bytes(b"%PDF-1.7 " + bytes(range(256)) * 10)
    b = tmp_path / "rapport é.csv"
    b.write_bytes(b"a,b\n1,2\n")  # bytes: write_text would give \r\n on Windows
    c = tmp_path / "data.unknownext"
    c.write_bytes(b"\x00\x01")
    return a, b, c


def test_matches_urllib3_encoding(files):
    a, b, c = files
    body = MultipartBody([("folder", "kaartdata"), ('note "x"\r\n', 'ünï "x"')],
                         [("files[]", a), ("files[]", b), ("extra", c)], boundary="b0undary")
    expected, content_type = encode_multipart_formdata([
        ("folder", "kaartdata"), ('note "x"\r\n', 'ünï "x"'),
        ("files[]", (a.name, a.read_bytes(), "application/pdf")),
        ("files[]", (b.name, b.read_bytes(), content_type_of(b))),  # Windows reads types from the registry
        ("extra", (c.name, c.read_bytes(), "application/octet-stream")),
    ], boundary="b0undary")
    assert body.content_type == content_type
    assert body.read() == expected and len(body) == len(expected)


def test_parts_as_a_server_sees_them(files):
    a, b, _ = files
    with MultipartBody([("folder", "kaartdata")], [("files[]", a), ("files[]", b)]) as body:
        parts = parse(body.read(), body.content_type)
    assert parts == [
        ("folder", None, None, b"kaartdata"),
        ("files[]", "kaart.pdf", "application/pdf", a.read_bytes()),
        ("files[]", "rapport é.csv", content_type_of(b), b"a,b\n1,2\n"),
    ]


def test_reads_in_blocks_and_rewinds(tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(b"x" * (3 * CHUNK + 17))
    body = MultipartBody([("folder", "f")], [("files[]", big)])
    chunks = list(body)
    assert all(len(chunk) <= CHUNK for chunk in chunks) and len(chunks) > 3
    assert body.tell() == len(body) == sum(map(len, chunks)) and body.read(10) == b""
    body.seek(0)
    small = []
    while True:
        chunk = body.read(1000)
        if not chunk:
            break
        assert len(chunk) <= 1000
        small.append(chunk)
    assert b"".join(small) == b"".join(chunks)
    with pytest.raises(OSError):
        body.seek(5)


def test_requests_streams_it_with_content_length(files):
    a, _, _ = files
    body = MultipartBody([("folder", "x")], [("files[]", a)])
    prepared = requests.Request("POST", "https://api.example/upload", data=body,
                                headers={"Content-Type": body.content_type}).prepare()
    assert prepared.body is body  # not materialised in memory
    assert prepared.headers["Content-Length"] == str(len(body))
    assert "Transfer-Encoding" not in prepared.headers


def test_describe_never_holds_contents(files):
    a, _, _ = files
    body = MultipartBody([("folder", "kaartdata"), ("auth", "Bearer abc.def")], [("files[]", a)])
    described = body.describe()
    assert described == {
        "contentType": "multipart/form-data", "bytes": len(body),
        "fields": [{"name": "folder", "value": "kaartdata"}, {"name": "auth", "value": "Bearer ***"}],
        "files": [{"field": "files[]", "filename": "kaart.pdf", "path": str(a), "bytes": a.stat().st_size,
                   "contentType": "application/pdf"}],
    }


def test_missing_file_and_directory(tmp_path):
    with pytest.raises(ConfigError) as e:
        MultipartBody(files=[("files[]", tmp_path / "nope.pdf")])
    assert e.value.code == "file_not_found" and e.value.exit_code == 2
    with pytest.raises(UsageError):
        MultipartBody(files=[("files[]", tmp_path)])


def test_file_that_shrinks_during_upload(tmp_path):
    f = tmp_path / "growing.log"
    f.write_bytes(b"x" * 100)
    body = MultipartBody(files=[("files[]", f)])
    f.write_bytes(b"x" * 10)
    with pytest.raises(ConfigError) as e:
        body.read()
    assert e.value.code == "file_changed"
    body.close()


def test_end_to_end_over_a_local_socket(files):
    """requests + urllib3 send the stream with Content-Length; the server parses the parts."""
    a, b, _ = files
    received = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            received["headers"] = dict(self.headers)
            received["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    try:
        with MultipartBody([("folder", "kaartdata")], [("files[]", a), ("files[]", b)]) as body:
            response = requests.Session().request(
                "POST", f"http://127.0.0.1:{server.server_port}/upload", data=body,
                headers={"Content-Type": body.content_type}, timeout=10)
            expected_length = len(body)
    finally:
        thread.join(10)
        server.server_close()
    assert response.status_code == 201
    assert "Transfer-Encoding" not in received["headers"]
    assert int(received["headers"]["Content-Length"]) == expected_length == len(received["body"])
    parts = parse(received["body"], received["headers"]["Content-Type"])
    assert [(p[0], p[1]) for p in parts] == [("folder", None), ("files[]", "kaart.pdf"),
                                             ("files[]", "rapport é.csv")]
    assert parts[1][3] == a.read_bytes()
