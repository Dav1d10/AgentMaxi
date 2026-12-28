import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import StreamingResponse
from mangum import Mangum

from maxi.api.app import create_app

FAKE_BODY = "synthetic-private-body"
FAKE_QUERY = "synthetic-private-query"
FAKE_AUTHORIZATION = "Bearer synthetic-private-token"
FAKE_REQUEST_ID = "synthetic-client-id"
FAKE_EXCEPTION = "synthetic-private-exception"
FAILURE_PATH = "/synthetic-private-path"


async def fail(request: Request) -> None:
    raise RuntimeError(
        f"{FAKE_EXCEPTION}: {await request.body()!r}, "
        f"{request.url.query}, {request.headers['authorization']}"
    )


async def fail_after_response_starts() -> StreamingResponse:
    async def content() -> AsyncIterator[bytes]:
        yield b"partial"
        raise RuntimeError(FAKE_EXCEPTION)

    return StreamingResponse(content())


@pytest.mark.parametrize("through_lambda", [False, True])
def test_failure_does_not_expose_request_data(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    through_lambda: bool,
) -> None:
    monkeypatch.setenv("MAXI_ENVIRONMENT", "development")
    monkeypatch.setenv("MAXI_LOG_LEVEL", "WARNING")
    app = create_app()
    app.add_api_route(FAILURE_PATH, fail, methods=["POST"])
    headers = {"authorization": FAKE_AUTHORIZATION, "x-request-id": FAKE_REQUEST_ID}

    if through_lambda:
        caplog.set_level(logging.INFO)
        event = {
            "version": "2.0",
            "rawPath": FAILURE_PATH,
            "rawQueryString": f"private={FAKE_QUERY}",
            "headers": {"host": "example.execute-api.amazonaws.com", **headers},
            "requestContext": {
                "http": {
                    "method": "POST",
                    "path": FAILURE_PATH,
                    "sourceIp": "127.0.0.1",
                }
            },
            "body": FAKE_BODY,
            "isBase64Encoded": False,
        }
        with asyncio.Runner():
            result = Mangum(app)(event, {})
        status, body = result["statusCode"], result["body"]
    else:

        async def post() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                return await client.post(
                    FAILURE_PATH,
                    params={"private": FAKE_QUERY},
                    headers=headers,
                    content=FAKE_BODY,
                )

        response = asyncio.run(post())
        status, body = response.status_code, response.text

    captured = capsys.readouterr()
    assert status == 500
    payload = json.loads(body)
    request_id = payload["request_id"]
    assert UUID(request_id).version == 4
    assert payload == {"error": "internal_server_error", "request_id": request_id}
    record = json.loads(captured.err)
    assert record["event"] == "request_failed"
    assert record["level"] == "ERROR"
    assert record["status_code"] == 500
    assert record["environment"] == "development"
    assert record["request_id"] == request_id
    assert record["exception_type"] == "builtins.RuntimeError"
    assert record["stack"][-1].startswith(f"{Path(__file__).name}:")
    assert all("/" not in frame for frame in record["stack"])
    assert record["stack"][-1].endswith(" fail")
    for sensitive in (
        FAKE_BODY,
        FAKE_QUERY,
        FAKE_AUTHORIZATION,
        FAKE_REQUEST_ID,
        FAKE_EXCEPTION,
        FAILURE_PATH,
    ):
        assert sensitive not in captured.err
        assert sensitive not in captured.out
        assert sensitive not in caplog.text
        assert sensitive not in body


def test_failure_after_response_starts_is_sanitized(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAXI_LOG_LEVEL", "ERROR")
    app = create_app()
    app.add_api_route(FAILURE_PATH, fail_after_response_starts, methods=["GET"])
    event = {
        "version": "2.0",
        "rawPath": FAILURE_PATH,
        "rawQueryString": "",
        "headers": {"host": "example.execute-api.amazonaws.com"},
        "requestContext": {
            "http": {"method": "GET", "path": FAILURE_PATH, "sourceIp": "127.0.0.1"}
        },
        "isBase64Encoded": False,
    }

    with asyncio.Runner():
        result = Mangum(app)(event, {})

    captured = capsys.readouterr()
    record = json.loads(captured.err)
    assert result["statusCode"] == 500
    assert record["event"] == "request_failed"
    assert record["request_id"] in caplog.text
    for output in (result["body"], captured.err, captured.out, caplog.text):
        assert FAKE_EXCEPTION not in output


def test_uvicorn_logs_one_safe_record_per_request(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MAXI_ENVIRONMENT", raising=False)
    monkeypatch.delenv("MAXI_LOG_LEVEL", raising=False)

    async def get_health() -> httpx.Response:
        server = uvicorn.Server(uvicorn.Config(create_app(), port=0))
        serving = asyncio.create_task(server.serve())
        try:
            async with asyncio.timeout(10):
                while not server.started:  # noqa: ASYNC110 - Uvicorn has no event.
                    await asyncio.sleep(0.01)
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(trust_env=False) as client:
                return await client.get(
                    f"http://127.0.0.1:{port}/health", params={"private": FAKE_QUERY}
                )
        finally:
            server.should_exit = True
            await serving

    response = asyncio.run(get_health())

    captured = capsys.readouterr()
    assert response.status_code == 200
    lines = [line for line in captured.err.splitlines() if line.startswith("{")]
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "request_completed"
    assert record["level"] == "INFO"
    assert record["environment"] == "local"
    assert record["status_code"] == 200
    assert UUID(record["request_id"]).version == 4
    assert FAKE_QUERY not in captured.err + captured.out
