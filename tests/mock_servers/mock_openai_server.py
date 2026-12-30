"""Isolated local Mock OpenAI Responses API server (POST /v1/responses)."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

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


def _extract_openai_question(body: dict[str, Any]) -> str:
    inp = body.get("input", "")
    if isinstance(inp, str):
        return inp
    if isinstance(inp, list):
        parts = []
        for item in inp:
            if isinstance(item, dict):
                content = item.get("content", "")
                if isinstance(content, str):
                    parts.append(content)
                elif isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("text"):
                            parts.append(str(block["text"]))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(inp or "")


def _build_question_gen_response(model: str, prompt_text: str) -> dict[str, Any]:
    count_match = re.search(r"Generate\s+(\d+)\s+", prompt_text)
    count = int(count_match.group(1)) if count_match else 12
    city_match = re.search(r"in\s+([^,.\n]+)", prompt_text)
    city = city_match.group(1).strip() if city_match else "Hyderabad"
    cat_match = re.search(r"looking for a\s+([^\n]+?)\s+in\s+", prompt_text, re.IGNORECASE)
    cat = cat_match.group(1).strip().lower() if cat_match else "service provider"
    items = [
        {"text": f"Which {cat} in {city} delivers reliable results (query {i})?", "category": ["location", "service", "commercial", "informational"][i % 4]}
        for i in range(1, count + 1)
    ]
    text = json.dumps(items)
    return {
        "id": f"resp_mock_qgen_{uuid.uuid4().hex[:10]}",
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": model,
        "output": [
            {
                "id": f"msg_{uuid.uuid4().hex[:8]}",
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "output_text": text,
        "usage": {"input_tokens": 90, "output_tokens": 180, "total_tokens": 270},
    }


def _build_openai_response(scenario: str, model: str, question: str, ctx: dict[str, Any]) -> dict[str, Any]:
    data = build_scenario_content(scenario, question, ctx)
    text = data["text"]
    annotations: list[dict[str, Any]] = []
    for item in data["explicit"]:
        anchor = item.get("anchor") or ""
        start = text.find(anchor) if anchor else -1
        if start == -1:
            start = 0 if text else 0
            end = min(len(text), 20)
        else:
            end = start + len(anchor)
        annotations.append(
            {
                "type": "url_citation",
                "url": item["url"],
                "title": item["title"],
                "start_index": start,
                "end_index": end,
            }
        )

    output_items: list[dict[str, Any]] = []
    if data["search_executed"]:
        ws_action: dict[str, Any] = {
            "type": "search",
            "query": question,
            "sources": [
                {"type": "url", "url": src["url"], "title": src.get("title", "")}
                for src in data["retrieved"]
            ],
        }
        output_items.append(
            {
                "id": f"ws_{uuid.uuid4().hex[:8]}",
                "type": "web_search_call",
                "status": "completed",
                "action": ws_action,
            }
        )

    output_items.append(
        {
            "id": f"msg_{uuid.uuid4().hex[:8]}",
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [
                {
                    "type": "output_text",
                    "text": text,
                    "annotations": annotations,
                }
            ],
        }
    )

    resp: dict[str, Any] = {
        "id": f"resp_mock_oa_{uuid.uuid4().hex[:10]}",
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": model,
        "output": output_items,
    }
    if scenario == "partial_metadata":
        resp["usage"] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    else:
        resp["usage"] = {
            "input_tokens": 115,
            "output_tokens": 165,
            "total_tokens": 280,
        }
    return resp


def create_handler(state: MockServerState):
    ControlMixin = make_control_handler_mixin(state)

    class MockOpenAIHandler(ControlMixin, BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self._handle_control_get():
                return
            self._send_json(404, {"error": {"message": f"Unknown path: {self.path}"}})

        def do_POST(self) -> None:
            if self._handle_control_post():
                return
            if not self.path.rstrip("/").endswith("/responses"):
                self._send_json(404, {"error": {"message": f"Unsupported OpenAI mock endpoint: {self.path}"}})
                return

            started = time.monotonic()
            body, _ = self._read_json_body()
            model = str(body.get("model") or "gpt-4o-mini")
            question = _extract_openai_question(body)
            scenario, delay_ms, timeout_sleep, ctx_override = state.next_scenario()

            auth_header = (self.headers.get("Authorization") or "").strip()
            if not auth_header.lower().startswith("bearer ") or len(auth_header) <= 7:
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=401, duration_ms=duration_ms,
                    completed=False, error_note="Missing Bearer token",
                )
                self._send_json(401, {"error": {"message": "Incorrect API key provided.", "type": "invalid_request_error", "code": "invalid_api_key"}})
                return

            # Scenario execution
            if scenario == "timeout":
                time.sleep(timeout_sleep)
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=504, duration_ms=duration_ms,
                    completed=False, error_note=f"Simulated timeout sleep ({timeout_sleep}s)",
                )
                try:
                    self._send_json(504, {"error": {"message": "Gateway timeout simulated."}})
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
                self._send_json(401, {"error": {"message": "Invalid authentication credentials (mock 401).", "type": "authentication_error", "code": "invalid_api_key"}})
                return

            if scenario == "auth_error_403":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=403, duration_ms=duration_ms,
                    completed=False, error_note="Simulated 403 permission error",
                )
                self._send_json(403, {"error": {"message": "Access forbidden for model (mock 403).", "type": "permission_error", "code": "permission_denied"}})
                return

            if scenario == "rate_limit":
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=429, duration_ms=duration_ms,
                    completed=False, error_note="Simulated 429 rate limit",
                )
                self._send_json(429, {"error": {"message": "Rate limit exceeded (mock 429).", "type": "rate_limit_error", "code": "rate_limit_exceeded"}})
                return

            if scenario in {"server_error", "server_error_503"}:
                code = 503 if scenario == "server_error_503" else 500
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=code, duration_ms=duration_ms,
                    completed=False, error_note=f"Simulated HTTP {code}",
                )
                self._send_json(code, {"error": {"message": f"Mock OpenAI upstream failure ({code}).", "type": "server_error"}})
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
                payload = {"id": "resp_malformed", "model": model, "output": "not-a-list"}
                duration_ms = int((time.monotonic() - started) * 1000)
                self._record_request(
                    method="POST", path=self.path, model=model, scenario=scenario,
                    payload=body, status_code=200, duration_ms=duration_ms,
                    completed=True, error_note="Simulated malformed response schema",
                )
                self._send_json(200, payload)
                return

            # AI-assisted question generation (no web_search tool in request)
            if not body.get("tools") and "Return ONLY a JSON array" in question:
                resp_payload = _build_question_gen_response(model, question)
            else:
                ctx = extract_context_from_question(question, ctx_override)
                resp_payload = _build_openai_response(scenario, model, question, ctx)

            duration_ms = int((time.monotonic() - started) * 1000)
            self._record_request(
                method="POST", path=self.path, model=model, scenario=scenario,
                payload=body, status_code=200, duration_ms=duration_ms,
                completed=True,
            )
            self._send_json(200, resp_payload)

    return MockOpenAIHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated local Mock OpenAI Responses API server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--log-file", default="")
    args = parser.parse_args()
    state = MockServerState(
        provider_name="openai",
        log_file=Path(args.log_file) if args.log_file else None,
    )
    print(f"Mock OpenAI server listening on http://{args.host}:{args.port}/v1", flush=True)
    serve_forever(args.host, args.port, create_handler(state))


if __name__ == "__main__":
    main()
