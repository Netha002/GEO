"""Isolated local Mock Google Gemini API server (POST /v1beta/models/<model>:generateContent)."""
from __future__ import annotations

import argparse
import re
import sys
import time
from html import escape as html_escape
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

# Ensure project root is importable when invoked as a standalone script.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.mock_servers.common import (
    MockServerState,
    build_scenario_content,
    extract_context_from_question,
    make_control_handler_mixin,
    serve_forever,
)

_MODEL_PATH_RE = re.compile(r"/v1(?:beta)?/models/([^/:]+):generateContent")


def _extract_gemini_question(body: dict[str, Any]) -> str:
    contents = body.get("contents") or []
    parts: list[str] = []
    if isinstance(contents, str):
        return contents
    if isinstance(contents, dict):
        contents = [contents]
    for item in contents:
        if isinstance(item, dict):
            for part in item.get("parts") or []:
                if isinstance(part, dict) and part.get("text"):
                    parts.append(str(part["text"]))
        elif isinstance(item, str):
            parts.append(item)
    return "\n".join(parts)


def _build_gemini_response(scenario: str, model: str, question: str, ctx: dict[str, Any]) -> dict[str, Any]:
    data = build_scenario_content(scenario, question, ctx)
    text = data["text"]
    explicit_urls = {item["url"]: item for item in data["explicit"]}

    grounding_chunks: list[dict[str, Any]] = []
    grounding_supports: list[dict[str, Any]] = []

    for idx, src in enumerate(data["retrieved"]):
        grounding_chunks.append({"web": {"uri": src["url"], "title": src.get("title", "")}})
        if src["url"] in explicit_urls:
            anchor = explicit_urls[src["url"]].get("anchor") or ""
            start = text.find(anchor) if anchor else -1
            if start == -1:
                start = 0
                end = min(len(text), 20)
            else:
                end = start + len(anchor)
            grounding_supports.append(
                {
                    "segment": {
                        "startIndex": start,
                        "endIndex": end,
                        "text": text[start:end] if text else anchor,
                    },
                    "groundingChunkIndices": [idx],
                }
            )

    candidate: dict[str, Any] = {
        "content": {
            "role": "model",
            "parts": [{"text": text}],
        },
        "finishReason": "STOP",
    }

    if scenario == "partial_metadata":
        # Deliberately omit groundingMetadata and test zero token counts
        usage_metadata = {
            "promptTokenCount": 0,
            "candidatesTokenCount": 0,
            "totalTokenCount": 0,
        }
    else:
        if data["search_executed"]:
            encoded_q = quote_plus(question)
            safe_q = html_escape(question, quote=True)
            candidate["groundingMetadata"] = {
                "webSearchQueries": [question],
                "searchEntryPoint": {
                    "renderedContent": (
                        "<div class='gemini-search-suggestions'>"
                        f"<a href='https://www.google.com/search?q={encoded_q}' target='_blank' rel='noopener noreferrer'>{safe_q}</a>"
                        "</div>"
                    )
                },
                "groundingChunks": grounding_chunks,
                "groundingSupports": grounding_supports,
            }
        usage_metadata = {
            "promptTokenCount": 95,
            "candidatesTokenCount": 140,
            "totalTokenCount": 235,
        }

    return {
        "candidates": [candidate],
        "modelVersion": model,
        "usageMetadata": usage_metadata,
    }


def create_handler(state: MockServerState):
    ControlMixin = make_control_handler_mixin(state)

    class MockGeminiHandler(ControlMixin, BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self._handle_control_get():
                return
            self._send_json(404, {"error": {"message": f"Unknown path: {self.path}"}})

        def do_POST(self) -> None:
            if self._handle_control_post():
                return

            path_no_qs = self.path.split("?", 1)[0]
            match = _MODEL_PATH_RE.search(path_no_qs)
            if not match:
                self._send_json(404, {"error": {"code": 404, "message": f"Unsupported Gemini mock endpoint: {path_no_qs}", "status": "NOT_FOUND"}})
                return

            started = time.monotonic()
            model = match.group(1)
            body, _ = self._read_json_body()
            question = _extract_gemini_question(body)
            scenario, delay_ms, timeout_sleep, ctx_override = state.next_scenario()

            api_key_hdr = (self.headers.get("x-goog-api-key") or "").strip()
            has_query_key = "key=" in self.path
            if not api_key_hdr and not has_query_key:
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=403, duration_ms=duration_ms,
                    completed=False, error_note="Missing Gemini API key",
                )
                self._send_json(403, {"error": {"code": 403, "message": "Method doesn't allow unregistered callers.", "status": "PERMISSION_DENIED"}})
                return

            if scenario == "timeout":
                time.sleep(timeout_sleep)
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=504, duration_ms=duration_ms,
                    completed=False, error_note=f"Simulated timeout sleep ({timeout_sleep}s)",
                )
                try:
                    self._send_json(504, {"error": {"code": 504, "message": "Deadline expired (mock 504).", "status": "DEADLINE_EXCEEDED"}})
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return

            if scenario == "slow_response":
                time.sleep((delay_ms or 800) / 1000.0)
            elif delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

            if scenario == "auth_error":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=401, duration_ms=duration_ms,
                    completed=False, error_note="Simulated 401 auth error",
                )
                self._send_json(401, {"error": {"code": 401, "message": "API_KEY_INVALID: Invalid API key (mock 401).", "status": "UNAUTHENTICATED"}})
                return

            if scenario == "auth_error_403":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=403, duration_ms=duration_ms,
                    completed=False, error_note="Simulated 403 permission error",
                )
                self._send_json(403, {"error": {"code": 403, "message": "PERMISSION_DENIED: Caller does not have permission (mock 403).", "status": "PERMISSION_DENIED"}})
                return

            if scenario == "rate_limit":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=429, duration_ms=duration_ms,
                    completed=False, error_note="Simulated 429 rate limit",
                )
                self._send_json(429, {"error": {"code": 429, "message": "Quota exceeded (mock 429).", "status": "RESOURCE_EXHAUSTED"}})
                return

            if scenario in {"server_error", "server_error_503"}:
                code = 503 if scenario == "server_error_503" else 500
                status_text = "UNAVAILABLE" if code == 503 else "INTERNAL"
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=code, duration_ms=duration_ms,
                    completed=False, error_note=f"Simulated HTTP {code}",
                )
                self._send_json(code, {"error": {"code": code, "message": f"Mock Gemini upstream failure ({code}).", "status": status_text}})
                return

            if scenario == "invalid_json":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=200, duration_ms=duration_ms,
                    completed=False, error_note="Simulated invalid JSON body",
                )
                self._send_raw(200, "application/json", b"{not valid json!!!")
                return

            if scenario == "malformed_response":
                payload = {"candidates": "not-a-list", "modelVersion": model}
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=200, duration_ms=duration_ms,
                    completed=True, error_note="Simulated malformed response schema",
                )
                self._send_json(200, payload)
                return

            ctx = extract_context_from_question(question, ctx_override)
            resp_payload = _build_gemini_response(scenario, model, question, ctx)
            duration_ms = int((time.monotonic() - started) * 1000)
            self._record_request(
                method="POST", path=self.path, model=model, scenario=scenario,
                payload=body, status_code=200, duration_ms=duration_ms,
                completed=True,
            )
            self._send_json(200, resp_payload)

    return MockGeminiHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated local Mock Google Gemini API server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18082)
    parser.add_argument("--log-file", default="")
    args = parser.parse_args()
    state = MockServerState(
        provider_name="gemini",
        log_file=Path(args.log_file) if args.log_file else None,
    )
    print(f"Mock Gemini server listening on http://{args.host}:{args.port}", flush=True)
    serve_forever(args.host, args.port, create_handler(state))


if __name__ == "__main__":
    main()
