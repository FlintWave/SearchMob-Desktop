"""The update HTTP client: HTTPS to GitHub only, on every hop, with a fixed generic User-Agent."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from searchmob_desktop.update import (
    LATEST_RELEASE_API_URL,
    UPDATE_USER_AGENT,
    DisallowedUpdateURL,
    is_allowed_update_url,
    make_update_client,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://api.github.com/repos/FlintWave/SearchMob-Desktop/releases/latest",
        "https://github.com/FlintWave/SearchMob-Desktop/releases/download/v1/a.msi",
        "https://objects.githubusercontent.com/github-production-release-asset/1",
        "https://release-assets.githubusercontent.com/x",
        "https://github.com:443/x",
    ],
)
def test_allowed_urls(url: str) -> None:
    assert is_allowed_update_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/repos/x",
        "https://github.com.evil.example/x",
        "https://evilgithubusercontent.com/x",
        # Other githubusercontent.com hosts serve user content (raw files, gists, avatars).
        "https://raw.githubusercontent.com/someone/repo/main/SearchMob.msi",
        "https://gist.githubusercontent.com/x",
        "https://example.com/x",
        "https://user:pw@github.com/x",
        "https://github.com:8443/x",
        "ftp://github.com/x",
        "not a url",
    ],
)
def test_refused_urls(url: str) -> None:
    assert not is_allowed_update_url(url)


@respx.mock
@pytest.mark.asyncio
async def test_fixed_user_agent_and_no_identifying_headers() -> None:
    route = respx.get(LATEST_RELEASE_API_URL).respond(200, json={})
    async with make_update_client() as client:
        await client.get(LATEST_RELEASE_API_URL, headers={"Referer": "x", "Cookie": "a=b"})
    sent = route.calls.last.request
    assert sent.headers["User-Agent"] == UPDATE_USER_AGENT
    assert "Referer" not in sent.headers
    assert "Cookie" not in sent.headers


@respx.mock
@pytest.mark.asyncio
async def test_plain_http_request_is_refused() -> None:
    route = respx.get("http://api.github.com/x").respond(200)
    async with make_update_client() as client:
        with pytest.raises(DisallowedUpdateURL):
            await client.get("http://api.github.com/x")
    assert route.call_count == 0


@respx.mock
@pytest.mark.asyncio
async def test_redirect_to_plain_http_is_refused() -> None:
    respx.get("https://github.com/a").respond(302, headers={"Location": "http://github.com/b"})
    final = respx.get("http://github.com/b").respond(200)
    async with make_update_client() as client:
        with pytest.raises(DisallowedUpdateURL):
            await client.get("https://github.com/a")
    assert final.call_count == 0


@respx.mock
@pytest.mark.asyncio
async def test_redirect_to_foreign_host_is_refused() -> None:
    respx.get("https://github.com/a").respond(302, headers={"Location": "https://evil.example/b"})
    final = respx.get("https://evil.example/b").respond(200)
    async with make_update_client() as client:
        with pytest.raises(DisallowedUpdateURL):
            await client.get("https://github.com/a")
    assert final.call_count == 0


@respx.mock
@pytest.mark.asyncio
async def test_redirect_to_github_asset_host_is_followed() -> None:
    target = "https://objects.githubusercontent.com/b"
    respx.get("https://github.com/a").respond(302, headers={"Location": target})
    final = respx.get(target).respond(200, content=b"ok")
    async with make_update_client() as client:
        response = await client.get("https://github.com/a")
    assert response.content == b"ok"
    assert final.calls.last.request.headers["User-Agent"] == UPDATE_USER_AGENT


def test_client_ignores_environment_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    client = make_update_client()
    assert client.trust_env is False
    assert isinstance(client, httpx.AsyncClient)


@respx.mock
@pytest.mark.asyncio
async def test_netrc_credentials_are_never_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine api.github.com login someone password secret-token\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NETRC", str(netrc))
    route = respx.get(LATEST_RELEASE_API_URL).respond(200, json={})
    async with make_update_client() as client:
        await client.get(LATEST_RELEASE_API_URL)
    assert "Authorization" not in route.calls.last.request.headers
