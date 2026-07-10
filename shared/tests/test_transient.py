import httpx

from shared.retry.transient import is_transient_github_error, is_transient_git_sync_error


def test_is_transient_github_error() -> None:
    response = httpx.Response(429, request=httpx.Request("GET", "https://api.github.com/x"))
    assert is_transient_github_error(httpx.HTTPStatusError("rate", request=response.request, response=response))
    response_404 = httpx.Response(404, request=httpx.Request("GET", "https://api.github.com/x"))
    assert not is_transient_github_error(
        httpx.HTTPStatusError("missing", request=response_404.request, response=response_404)
    )
    assert is_transient_github_error(httpx.ConnectError("reset"))


def test_is_transient_git_sync_error() -> None:
    assert is_transient_git_sync_error("fatal: unable to access 'https://gitcode.com/x': The requested URL returned error: 502")
    assert not is_transient_git_sync_error("remote: not allowed to push to protected branch")
    assert not is_transient_git_sync_error("fatal: unable to access 'https://gitcode.com/x': The requested URL returned error: 403")
