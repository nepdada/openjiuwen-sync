import json

import httpx


def test_pulls_update_omits_null_json_fields(sync_client_factory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH"
        assert json.loads(request.content) == {
            "title": "updated",
            "body": "updated body",
            "description": "updated body",
        }
        return httpx.Response(
            200,
            json={"number": 29, "title": "updated", "body": "updated body", "state": "opened"},
        )

    client, http_client = sync_client_factory(handler, owner="openJiuwen", repo="test-sync")
    try:
        client.pulls.update(number=29, title="updated", body="updated body")
    finally:
        client.close()
        http_client.close()
