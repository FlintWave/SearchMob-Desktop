"""The served-search counter the updater reads so it never restarts mid-search."""

from __future__ import annotations

from starlette.testclient import TestClient

from searchmob_desktop.engines import EngineContext, SearchResult
from searchmob_desktop.server import activity
from searchmob_desktop.server.app import build_app


def test_counter_never_goes_negative() -> None:
    start = activity.in_flight()
    activity.begin()
    assert activity.in_flight() == start + 1
    activity.end()
    activity.end()
    assert activity.in_flight() == max(0, start - 1)


def test_search_in_progress_is_counted_and_released() -> None:
    seen: list[int] = []

    async def _metasearch(_ctx: EngineContext, _engines: object) -> list[SearchResult]:
        seen.append(activity.in_flight())
        return [SearchResult(title="t", url="https://a.example/", snippet="s", engine="e")]

    app = build_app(
        [lambda _c, _ctx: []],
        bound_port_getter=lambda: 8787,
        bound_host_getter=lambda: "127.0.0.1",
        metasearch=_metasearch,  # type: ignore[arg-type]
        host_allowlist_enabled=False,
    )
    before = activity.in_flight()
    client = TestClient(app, client=("127.0.0.1", 9))
    assert client.get("/search", params={"q": "x"}).status_code == 200
    assert seen and seen[0] >= before + 1
    assert activity.in_flight() == before
    # Non-search routes are not counted.
    client.get("/opensearch.xml")
    assert activity.in_flight() == before
