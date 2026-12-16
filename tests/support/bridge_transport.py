"""Test-only transport confined to one numeric loopback endpoint.

This module is not part of the public ExecIt API. The transport does not
interpret responses or implement execution, retry, or evidence semantics.
"""
from urllib.parse import urlsplit

import httpx2
from execit._retry import BeforeSendFailure


class LoopbackTransport(httpx2.AsyncBaseTransport):
    def __init__(self, base_url, *, provider="openai", before_send_failures=0):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path != "/v1"
                or parsed.port is None):
            raise ValueError("Expected a numeric loopback HTTP endpoint with a port and /v1 path")
        if type(before_send_failures) is not int or before_send_failures < 0:
            raise ValueError("Invalid failure count")
        self._base_url = base_url
        self._expected_url = {
            "openai": "https://api.openai.com/v1/chat/completions",
            "ollama": "http://127.0.0.1:11434/v1/chat/completions",
            "groq": "https://api.groq.com/openai/v1/chat/completions",
        }[provider]
        self.urls = []
        self._host = parsed.netloc
        self._remaining = before_send_failures
        self._transport = httpx2.AsyncHTTPTransport(retries=0, trust_env=False)

    async def handle_async_request(self, request):
        self.urls.append(str(request.url))
        if request.method != "POST" or str(request.url) != self._expected_url:
            raise ValueError("Unexpected test request")
        if self._remaining:
            self._remaining -= 1
            raise BeforeSendFailure("Injected failure before connection")
        headers = [(key, value) for key, value in request.headers.multi_items() if key.lower() != "host"]
        headers.append(("host", self._host))
        local_request = httpx2.Request(request.method, self._base_url + "/chat/completions",
                                       headers=headers, stream=request.stream,
                                       extensions=request.extensions)
        return await self._transport.handle_async_request(local_request)

    async def aclose(self):
        await self._transport.aclose()
