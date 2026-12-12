from __future__ import annotations

import httpx

from serve.executor import _error_message


def test_connect_failures_get_a_plain_message():
    message = _error_message(httpx.ConnectTimeout("[WinError 10060] A connection attempt failed"))
    assert message.startswith("could not reach GitHub")
    assert "Resume" in message
