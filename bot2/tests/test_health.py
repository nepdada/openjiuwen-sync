import json
from http.client import HTTPConnection

from bot2_ci_writeback.health import HealthServer


def test_health_server_returns_ok() -> None:
    server = HealthServer(host="127.0.0.1", port=18081)
    server.start_background()

    conn = HTTPConnection("127.0.0.1", 18081, timeout=2)
    conn.request("GET", "/health")
    response = conn.getresponse()
    assert response.status == 200
    payload = json.loads(response.read().decode())
    assert payload["status"] == "ok"
    assert payload["service"] == "bot2-ci-writeback"

    server.shutdown()
