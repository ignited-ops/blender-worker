"""转发的基本行为：请求和响应原样经过。"""

from __future__ import annotations

from tests.conftest import Stack


async def test_request_reaches_flamenco_and_headers_are_forwarded(stack: Stack) -> None:
    response = await stack.http.get("/echo/a%20b/%E4%B8%AD?x=1&y=%2F", headers={"X-Custom": "v"})
    assert response.status_code == 200
    data = response.json()
    assert data["method"] == "GET"
    assert data["raw_path"] == "/echo/a%20b/%E4%B8%AD"
    assert data["query"] == "x=1&y=%2F"
    assert data["headers"]["x-custom"] == "v"
    assert data["headers"]["x-forwarded-for"] == "127.0.0.1"
    assert data["headers"]["x-forwarded-proto"] == "http"
    assert response.headers["x-upstream"] == "default"


async def test_body_status_and_repeated_headers_pass_through(stack: Stack) -> None:
    posted = await stack.http.post("/echo", content="你好 flamenco")
    assert posted.json()["body"] == "你好 flamenco"
    assert posted.json()["method"] == "POST"

    refused = await stack.http.get("/status/418")
    assert refused.status_code == 418
    assert refused.text == "upstream says no"

    cookies = await stack.http.get("/cookies")
    assert cookies.headers.get_list("set-cookie") == ["a=1; Path=/", "b=2; Path=/"]


async def test_worker_prefix_is_stripped(stack: Stack) -> None:
    response = await stack.http.get("/w/default/echo/x?q=1")
    assert response.status_code == 200
    data = response.json()
    assert data["raw_path"] == "/echo/x"
    assert data["query"] == "q=1"
    assert data["headers"]["x-forwarded-prefix"] == "/w/default"

    missing = await stack.http.get("/w/nobody/echo")
    assert missing.status_code == 404
    assert "nobody" in missing.text and "default" in missing.text

    bare = await stack.http.get("/w/default", follow_redirects=False)
    assert bare.status_code == 307
    assert bare.headers["location"] == "/w/default/"
