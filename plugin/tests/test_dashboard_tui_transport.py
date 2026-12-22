"""HTTPS TUI requests use Serve identity without a bearer."""

import http.client
from unittest.mock import patch

import pytest
from agent_ops.dashboard_tui_transport import CredentialsRejected, DashboardClient


def test_https_without_token() -> None:
    origin = "https://host.example.invalid:8447"
    client = DashboardClient(origin, "")
    with patch.object(http.client, "HTTPSConnection") as connect:
        request = connect.return_value.request
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"api_version":1}'
        _ = client.get("/overview")
        assert request.call_args.kwargs["headers"] == {
            "Origin": origin,
            "X-Agent-Ops-Dashboard": "1",
        }
        response.status = 403
        with pytest.raises(CredentialsRejected):
            _ = client.get("/overview")
    with pytest.raises(ValueError, match="provide"):
        _ = DashboardClient("http://127.0.0.1", "")
