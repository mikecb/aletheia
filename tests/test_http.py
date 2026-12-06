"""Reading from other services: retries, waits and size caps."""

import io
import json
import urllib.error

import pytest

from aletheia import connectors, http
from aletheia.model import AletheiaError


class Body(io.BytesIO):
    def __init__(self, data: bytes, length: bool = True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def failing(code, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://x.example", code, "no", headers, None)


class Script:
    """Answers each request with the next item: an exception to raise or bytes."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return Body(answer)


def test_a_service_that_is_briefly_down_is_tried_again_with_growing_waits():
    waits = []
    script = Script(failing(503), urllib.error.URLError("reset"), b"ok")
    assert http.request("https://x.example", opener=script, sleep=waits.append) == b"ok"
    assert len(script.requests) == 3
    assert 0.5 <= waits[0] <= 1.0 and 1.0 <= waits[1] <= 2.0  # doubling, with jitter


def test_a_service_that_asks_callers_to_wait_is_waited_for_within_a_limit():
    waits = []
    script = Script(failing(429, "7"), failing(429, "3600"), b"ok")
    assert http.request("https://x.example", opener=script, sleep=waits.append) == b"ok"
    assert waits == [7.0, http.MAX_WAIT]


def test_retries_end_and_permanent_failures_are_not_retried():
    waits = []
    script = Script(*[failing(502)] * 4)
    with pytest.raises(http.FetchError, match="answered 502"):
        http.request("https://x.example", opener=script, sleep=waits.append, retries=3)
    assert len(script.requests) == 4 and len(waits) == 3

    script = Script(failing(404))
    with pytest.raises(http.FetchError, match="answered 404"):
        http.request("https://x.example", opener=script, sleep=waits.append)
    assert len(script.requests) == 1

    # A request that is not safe to repeat is not repeated.
    script = Script(failing(503))
    with pytest.raises(http.FetchError):
        http.request("https://x.example", data=b"code=1", opener=script, retries=0)
    assert len(script.requests) == 1 and script.requests[0].get_method() == "POST"


def test_a_response_larger_than_allowed_is_cut_off():
    with pytest.raises(http.TooLarge):
        http.request("https://x.example", opener=Script(b"x" * 100), max_bytes=99)

    # Without a length to go by, it is cut off as it is read.
    def unannounced(request, timeout):
        return Body(b"x" * (3 * http.CHUNK), length=False)

    with pytest.raises(http.TooLarge, match="more than"):
        http.request("https://x.example", opener=unannounced, max_bytes=2 * http.CHUNK)
    assert len(http.request("https://x.example", opener=unannounced, max_bytes=3 * http.CHUNK)) == (
        3 * http.CHUNK
    )


def test_connectors_retry_and_report_failures_in_their_own_terms(monkeypatch):
    catalogue = json.dumps({"vulnerabilities": []}).encode()
    script = Script(failing(503), catalogue)
    assert connectors.fetch_kev(opener=script, sleep=lambda s: None) == {"vulnerabilities": []}

    with pytest.raises(AletheiaError, match="could not fetch the KEV catalogue"):
        connectors.fetch_kev(
            opener=Script(failing(500), failing(500)), retries=1, sleep=lambda s: None
        )
    with pytest.raises(AletheiaError, match="not JSON"):
        connectors.fetch_kev(opener=Script(b"<html>"))
    with pytest.raises(AletheiaError, match="could not read the feed"):
        connectors.fetch_feed("https://pub.example", "kri", opener=Script(b"x" * 10), max_bytes=5)
    lines = connectors.fetch_feed(
        "https://pub.example", "kri", after="c1", opener=Script(b'{"cursor": "c2"}\n')
    )
    assert lines == ['{"cursor": "c2"}']
