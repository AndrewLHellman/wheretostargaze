import logging
import re

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import main as backend_main
from main import (
    MAX_LOGGED_BODY_CHARS,
    MAX_REQUEST_BODY_BYTES,
    RequestLoggingMiddleware,
    app,
)

LOG_FORMAT = "%(levelname)s:     %(name)s - %(message)s"


def _format_records(records: list[logging.LogRecord]) -> str:
    formatter = logging.Formatter(LOG_FORMAT)
    return "\n".join(formatter.format(record) for record in records)


def _create_echo_app(
    max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    max_logged_body_chars: int = MAX_LOGGED_BODY_CHARS,
) -> FastAPI:
    test_app = FastAPI()
    test_app.add_middleware(
        RequestLoggingMiddleware,
        max_body_bytes=max_body_bytes,
        max_logged_body_chars=max_logged_body_chars,
    )

    @test_app.post("/echo-json")
    async def echo_json(request: Request):
        return await request.json()

    @test_app.post("/echo-raw")
    async def echo_raw(request: Request):
        raw = await request.body()
        return {"length": len(raw), "hex": raw.hex()}

    @test_app.get("/ping")
    async def ping():
        return {"ok": True}

    return test_app


def test_probe1_raw_body_newline_injection_is_escaped(caplog):
    """Probe 1: Newline log injection in raw body must not forge a standalone INFO line."""
    client = TestClient(app)
    forged_body = b"inert-line1\nINFO:     main - FORGED_LOG_MARKER_12345"

    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        client.post(
            "/health",
            content=forged_body,
            headers={"Content-Type": "text/plain"},
        )

    formatted = _format_records(caplog.records)
    assert not re.search(
        r"^INFO:     main - FORGED_LOG_MARKER_12345$",
        formatted,
        flags=re.MULTILINE,
    )
    assert "inert-line1\\nINFO:     main - FORGED_LOG_MARKER_12345" in formatted


@pytest.mark.asyncio
async def test_path_newline_and_control_char_injection_is_escaped(caplog):
    """Control characters in ASGI request.url.path must be escaped in logs."""
    # Directly verify _sanitize_log_value escapes \r, \n, \t, ANSI, NUL, and Unicode line separators
    sanitized = backend_main._sanitize_log_value(
        "/ping\nINFO:     main - FORGED\r\t\x00\x1b[31m\u2028next"
    )
    assert sanitized == "/ping\\nINFO:     main - FORGED\\r\\t\\x00\\x1b[31m\\u2028next"

    echo_app = _create_echo_app()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/ping\nINFO:     main - FORGED_PATH_MARKER\x00\x1b[31m\u2028LINE2",
        "raw_path": b"/ping%0aINFO:%20%20%20%20%20main%20-%20FORGED_PATH_MARKER%00%1b[31m",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent_messages.append(message)

    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        await echo_app(scope, receive, send)

    formatted = _format_records(caplog.records)
    assert not re.search(
        r"^INFO:     main - FORGED_PATH_MARKER",
        formatted,
        flags=re.MULTILINE,
    )
    assert "\n" not in formatted
    assert "\u2028" not in formatted
    assert "\\x00" in formatted
    assert "\\x1b" in formatted
    assert "\\u2028" in formatted


def test_probe2_oversized_body_with_content_length_rejected_413(caplog):
    """Probe 2: Oversized 256 KiB body must return 413 and not log the end marker."""
    client = TestClient(app)
    large_body = (b"A" * (256 * 1024)) + b"LARGE_BODY_END_MARKER"

    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        response = client.post(
            "/health",
            content=large_body,
            headers={"Content-Type": "text/plain"},
        )

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large"}
    formatted = _format_records(caplog.records)
    assert "LARGE_BODY_END_MARKER" not in formatted


@pytest.mark.asyncio
async def test_oversized_chunked_stream_without_content_length_rejected_413(caplog):
    """Chunked request without Content-Length exceeding the cap must be rejected with 413."""
    echo_app = _create_echo_app(max_body_bytes=1024)
    chunks_yielded = 0

    async def oversized_stream():
        nonlocal chunks_yielded
        for _ in range(10):
            chunks_yielded += 1
            yield b"B" * 512
        yield b"STREAM_END_MARKER"

    transport = httpx.ASGITransport(app=echo_app)
    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            response = await ac.post(
                "/echo-raw",
                content=oversized_stream(),
                headers={"Content-Type": "application/octet-stream"},
            )

    assert response.status_code == 413
    assert response.json() == {"detail": "Request body too large"}
    # Middleware must stop reading once the 1024-byte limit is exceeded (3rd chunk of 512 bytes)
    assert chunks_yielded <= 3
    formatted = _format_records(caplog.records)
    assert "STREAM_END_MARKER" not in formatted


def test_body_within_limit_is_truncated_in_logs_but_intact_downstream(caplog):
    """Bodies <= 64 KiB and > 1 KiB reach handlers intact while log preview is truncated and single-line."""
    echo_app = _create_echo_app()
    client = TestClient(echo_app)
    payload = {"note": "X" * 2048 + "TAIL_MARKER", "nested": {"line": "a\nb"}}

    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        response = client.post("/echo-json", json=payload)

    assert response.status_code == 200
    assert response.json() == payload

    body_records = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Request Body:")]
    assert len(body_records) == 1
    assert "\n" not in body_records[0]
    assert "[truncated," in body_records[0]
    assert "TAIL_MARKER" not in body_records[0]


def test_non_utf8_binary_body_decoded_safely_and_preserved(caplog):
    """Non-UTF-8 binary bodies must not error during logging and must reach handlers intact."""
    echo_app = _create_echo_app()
    client = TestClient(echo_app)
    raw_bytes = b"\xff\xfe\x00\nFAKE_LINE"

    with caplog.at_level(logging.INFO, logger=backend_main.logger.name):
        response = client.post(
            "/echo-raw",
            content=raw_bytes,
            headers={"Content-Type": "application/octet-stream"},
        )

    assert response.status_code == 200
    assert response.json() == {"length": len(raw_bytes), "hex": raw_bytes.hex()}

    formatted = _format_records(caplog.records)
    assert "Error reading request body" not in formatted
    assert "\\x00\\nFAKE_LINE" in formatted


def test_sensitive_headers_redacted_at_debug_level(caplog):
    """Sensitive headers must be replaced with [REDACTED] at DEBUG level."""
    echo_app = _create_echo_app()
    client = TestClient(echo_app)

    with caplog.at_level(logging.DEBUG, logger=backend_main.logger.name):
        response = client.get(
            "/ping",
            headers={
                "Authorization": "Bearer super-secret-token",
                "Cookie": "session_id=secret-cookie-value",
                "Set-Cookie": "sid=secret-set-cookie",
                "X-Api-Key": "secret-api-key-123",
                "X-Custom-Header": "visible-value",
            },
        )

    assert response.status_code == 200
    header_logs = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Headers:")]
    assert len(header_logs) == 1
    header_log = header_logs[0]

    assert "super-secret-token" not in header_log
    assert "secret-cookie-value" not in header_log
    assert "secret-set-cookie" not in header_log
    assert "secret-api-key-123" not in header_log
    assert "'authorization': '[REDACTED]'" in header_log
    assert "'cookie': '[REDACTED]'" in header_log
    assert "'set-cookie': '[REDACTED]'" in header_log
    assert "'x-api-key': '[REDACTED]'" in header_log
    assert "'x-custom-header': 'visible-value'" in header_log
