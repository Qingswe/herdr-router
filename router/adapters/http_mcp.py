"""One authenticated HTTP POST or MCP tools/call. Never follow redirects."""

from dataclasses import replace
import http.client
import json
import os
from urllib.parse import urlsplit

from .base import Adapter


class HttpMcpAdapter(Adapter):
    name = "http_mcp"

    def _resolve(self, request, result):
        key = self.config.get("token_env")
        if key and not os.environ.get(key):
            return result.denied("token_unavailable")
        url = urlsplit(self.config["endpoint"])
        return replace(result, target_ref={"origin": f"{url.scheme}://{url.netloc}",
                                           "tool": self.config.get("tool")})

    def _send(self, request, result):
        cfg = self.config
        url = urlsplit(cfg["endpoint"])
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        payload = {"dispatch_id": request.dispatch_id, "prompt": request.prompt,
                   "kind": request.kind, "model": request.model, "effort": request.effort}
        if cfg.get("tool"):
            payload = {"jsonrpc": "2.0", "id": request.dispatch_id, "method": "tools/call",
                       "params": {"name": cfg["tool"], "arguments": payload}}
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Idempotency-Key": request.dispatch_id}
        if cfg.get("token_env"):
            token = os.environ.get(cfg["token_env"])
            if not token or not token.isascii() or any(c.isspace() for c in token):
                return result.denied("token_unavailable")
            headers["Authorization"] = "Bearer " + token
        client = None
        try:
            client = connection(url.hostname, url.port, timeout=cfg.get("timeout_s", 60))
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            client.request("POST", path, json.dumps(payload).encode(), headers)
            response = client.getresponse()
            if not 200 <= response.status < 300:
                return result.uncertain("http_unconfirmed")
            raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                return result.uncertain("oversized_receipt")
            reply = json.loads(raw)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            return result.uncertain("http_delivery_unknown")
        finally:
            if client is not None:
                client.close()
        if cfg.get("tool"):
            if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0" or "error" in reply
                    or reply.get("id") != request.dispatch_id or not isinstance(reply.get("result"), dict)):
                return result.uncertain("mcp_receipt_mismatch")
            reply = reply["result"]
            if reply.get("isError"):
                return result.uncertain("mcp_tool_error")
            reply = reply.get("structuredContent", reply)
        if (not isinstance(reply, dict) or reply.get("ack") is not True or reply.get("error")
                or reply.get("ok", True) is not True
                or reply.get("dispatch_id", request.dispatch_id) != request.dispatch_id):
            return result.uncertain("ack_required")
        return result.confirmed()
