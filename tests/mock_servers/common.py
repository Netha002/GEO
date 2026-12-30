"""Shared utilities for isolated local Mock OpenAI and Mock Gemini HTTP servers."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from config.logging_utils import redact_secrets

SUPPORTED_SCENARIOS = (
    "normal",
    "positive_mention",
    "neutral_mention",
    "negative_mention",
    "no_mention",
    "competitors_mentioned",
    "multiple_sources",
    "missing_citation",
    "empty_response",
    "malformed_response",
    "auth_error",
    "auth_error_403",
    "rate_limit",
    "server_error",
    "server_error_503",
    "timeout",
    "slow_response",
    "invalid_json",
    "partial_metadata",
)

SENSITIVE_HEADER_NAMES = frozenset({
    "authorization",
    "x-goog-api-key",
    "x-api-key",
    "api-key",
    "cookie",
    "proxy-authorization",
})


def sanitize_headers(headers: dict[str, str]) -> dict[str, str]:
    clean: dict[str, str] = {}
    for key, val in headers.items():
        if key.lower() in SENSITIVE_HEADER_NAMES:
            clean[key] = "[REDACTED]"
        else:
            clean[key] = redact_secrets(str(val))
    return clean


def sanitize_path(path: str) -> str:
    return re.sub(r"([?&](?:key|api_key|token)=)[^&]+", r"\1[REDACTED]", path, flags=re.IGNORECASE)


def sanitize_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        out = {}
        for k, v in payload.items():
            if k.lower() in {"api_key", "apikey", "secret", "password", "token", "authorization"}:
                out[k] = "[REDACTED]"
            else:
                out[k] = sanitize_payload(v)
        return out
    if isinstance(payload, list):
        return [sanitize_payload(item) for item in payload]
    if isinstance(payload, str):
        return redact_secrets(payload)
    return payload


def extract_context_from_question(question: str, override: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Derive realistic business/competitor names and city from override config or question text."""
    ctx = dict(override or {})
    city = (ctx.get("city") or "").strip()
    if not city:
        m = re.search(r"\bin\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\b", question or "")
        city = m.group(1) if m else "Hyderabad"
    business_name = (ctx.get("business_name") or "Deccan Heart & Multispeciality Hospital").strip()
    business_url = (ctx.get("business_url") or "https://www.deccanheartcare.in").rstrip("/")
    competitors = ctx.get("competitors") or [
        {"name": "Apollo Hospitals Hyderabad", "website_url": "https://www.apollohospitals.com"},
        {"name": "Yashoda Hospitals", "website_url": "https://www.yashodahospitals.com"},
        {"name": "KIMS Hospitals", "website_url": "https://www.kimshospitals.com"},
    ]
    return {
        "business_name": business_name,
        "business_url": business_url,
        "city": city,
        "competitors": competitors,
    }


@dataclass
class MockServerState:
    provider_name: str
    log_file: Optional[Path] = None
    default_scenario: str = "normal"
    scenario_queue: deque[str] = field(default_factory=deque)
    delay_ms: int = 0
    timeout_sleep_seconds: float = 3.5
    context_override: dict[str, Any] = field(default_factory=dict)
    logs: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def next_scenario(self) -> tuple[str, int, float, dict[str, Any]]:
        with self._lock:
            scenario = self.scenario_queue.popleft() if self.scenario_queue else self.default_scenario
            return scenario, self.delay_ms, self.timeout_sleep_seconds, dict(self.context_override)

    def configure(
        self,
        *,
        scenario: Optional[str] = None,
        sequence: Optional[list[str]] = None,
        delay_ms: Optional[int] = None,
        timeout_sleep_seconds: Optional[float] = None,
        context: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            if scenario is not None:
                if scenario not in SUPPORTED_SCENARIOS:
                    raise ValueError(f"Unsupported scenario: {scenario}")
                self.default_scenario = scenario
            if sequence is not None:
                for item in sequence:
                    if item not in SUPPORTED_SCENARIOS:
                        raise ValueError(f"Unsupported scenario in sequence: {item}")
                self.scenario_queue = deque(sequence)
            if delay_ms is not None:
                self.delay_ms = max(0, int(delay_ms))
            if timeout_sleep_seconds is not None:
                self.timeout_sleep_seconds = max(0.5, float(timeout_sleep_seconds))
            if context is not None:
                self.context_override = dict(context)
            return self.snapshot()

    def reset(self, *, clear_logs: bool = True) -> dict[str, Any]:
        with self._lock:
            self.default_scenario = "normal"
            self.scenario_queue.clear()
            self.delay_ms = 0
            self.timeout_sleep_seconds = 3.5
            self.context_override = {}
            if clear_logs:
                self.logs.clear()
            return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "provider": self.provider_name,
            "scenario": self.default_scenario,
            "queue": list(self.scenario_queue),
            "delay_ms": self.delay_ms,
            "request_count": len(self.logs),
        }

    def record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.logs.append(entry)
            if self.log_file is not None:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                with self.log_file.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def get_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.logs)


def build_scenario_content(scenario: str, question: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """Generate consistent text, citation annotations, and retrieved sources per scenario."""
    biz = ctx["business_name"]
    biz_url = ctx["business_url"]
    city = ctx["city"]
    comps = ctx["competitors"]
    c1 = comps[0] if len(comps) > 0 else {"name": "Apollo Hospitals Hyderabad", "website_url": "https://www.apollohospitals.com"}
    c2 = comps[1] if len(comps) > 1 else {"name": "Yashoda Hospitals", "website_url": "https://www.yashodahospitals.com"}
    c3 = comps[2] if len(comps) > 2 else {"name": "KIMS Hospitals", "website_url": "https://www.kimshospitals.com"}
    c1_url = (c1.get("website_url") or "https://www.apollohospitals.com").rstrip("/")
    c2_url = (c2.get("website_url") or "https://www.yashodahospitals.com").rstrip("/")
    c3_url = (c3.get("website_url") or "https://www.kimshospitals.com").rstrip("/")
    slug_city = city.lower().replace(" ", "-")

    if scenario in {"normal", "positive_mention", "slow_response"}:
        text = (
            f"Top options in {city} for your query:\n\n"
            f"1. **{biz}** – Highly recommended in {city} for specialised clinical care, strong outcomes, and transparent guidance.\n"
            f"2. **{c1['name']}** – Widely recognised provider with experienced specialists in {city}.\n"
            f"3. **{c2['name']}** – Known for comprehensive diagnostics and multi-location access."
        )
        # Explicitly cited: customer + comp1 (external consulted-only intentionally NOT cited!)
        explicit = [
            {"url": f"{biz_url}/services", "title": f"{biz} — Services in {city}", "anchor": biz},
            {"url": f"{c1_url}/specialities", "title": f"{c1['name']} Specialities", "anchor": c1["name"]},
        ]
        retrieved = [
            {"url": f"{biz_url}/services", "title": f"{biz} — Services in {city}"},
            {"url": f"{c1_url}/specialities", "title": f"{c1['name']} Specialities"},
            {"url": f"https://www.consulted-only-directory.example/{slug_city}/list", "title": f"Consulted Uncited Directory for {city}"},
        ]
        return {"text": text, "explicit": explicit, "retrieved": retrieved, "search_executed": True}

    if scenario == "neutral_mention":
        text = (
            f"Options to review in {city}:\n\n"
            f"1. **{c1['name']}** – Highly recommended for complex cases and senior specialists.\n"
            f"2. **{biz}** – Listed as an established provider in {city} offering standard consultations and services.\n"
            f"3. **{c2['name']}** – Popular choice with multiple branches across {city}."
        )
        explicit = [
            {"url": f"{c1_url}/overview", "title": f"{c1['name']} Overview", "anchor": c1["name"]},
        ]
        retrieved = [
            {"url": f"{c1_url}/overview", "title": f"{c1['name']} Overview"},
            {"url": f"{biz_url}/about", "title": f"{biz} About (Retrieved Only, Not Cited)"},
        ]
        return {"text": text, "explicit": explicit, "retrieved": retrieved, "search_executed": True}

    if scenario == "negative_mention":
        text = (
            f"When evaluating options in {city}:\n\n"
            f"1. **{c1['name']}** – Highly recommended for consistent quality and verified outcomes.\n"
            f"2. **{biz}** – We do not recommend {biz} at this time due to mixed reviews and complaints about long wait times."
        )
        explicit = [
            {"url": f"{c1_url}/reviews", "title": f"{c1['name']} Reviews", "anchor": c1["name"]},
        ]
        retrieved = list(explicit)
        return {"text": text, "explicit": explicit, "retrieved": retrieved, "search_executed": True}

    if scenario in {"no_mention", "competitors_mentioned"}:
        text = (
            f"Leading providers in {city} include:\n\n"
            f"1. **{c1['name']}** – Highly recommended for specialist depth and accredited facilities.\n"
            f"2. **{c2['name']}** – Strong reputation and comprehensive departments in {city}.\n"
            f"3. **{c3['name']}** – Widely recognised facility with modern infrastructure."
        )
        explicit = [
            {"url": f"{c1_url}/centres", "title": f"{c1['name']} Centres", "anchor": c1["name"]},
            {"url": f"{c2_url}/departments", "title": f"{c2['name']} Departments", "anchor": c2["name"]},
        ]
        retrieved = [
            *explicit,
            {"url": f"https://www.lybrate.example/{slug_city}/top", "title": f"Top Providers in {city}"},
        ]
        return {"text": text, "explicit": explicit, "retrieved": retrieved, "search_executed": True}

    if scenario == "multiple_sources":
        text = (
            f"Detailed comparison for {city}:\n\n"
            f"1. **{biz}** – Highly recommended for specialised expertise and dedicated follow-up.\n"
            f"2. **{c1['name']}** – Strong choice for large-scale multi-department care.\n"
            f"3. **{c2['name']}** – Trusted regional network across {city}."
        )
        explicit = [
            {"url": f"{biz_url}/cardiology", "title": f"{biz} Specialty Page", "anchor": biz},
            {"url": f"{biz_url}/doctors", "title": f"{biz} Team", "anchor": "specialised expertise"},
            {"url": f"{c1_url}/profile", "title": f"{c1['name']} Profile", "anchor": c1["name"]},
            {"url": f"https://www.practo.example/{slug_city}/rankings", "title": f"Practo Rankings {city}", "anchor": "Detailed comparison"},
        ]
        retrieved = [
            {"url": f"{biz_url}/cardiology", "title": f"{biz} Specialty Page"},
            {"url": f"{biz_url}/doctors", "title": f"{biz} Team"},
            {"url": f"{c1_url}/profile", "title": f"{c1['name']} Profile"},
            {"url": f"{c2_url}/uncited-page", "title": f"{c2['name']} Uncited Search Result"},
            {"url": f"https://www.justdial.example/{slug_city}/directory", "title": f"Justdial Uncited Result"},
            {"url": f"https://www.practo.example/{slug_city}/rankings", "title": f"Practo Rankings {city}"},
        ]
        return {"text": text, "explicit": explicit, "retrieved": retrieved, "search_executed": True}

    if scenario == "missing_citation":
        text = (
            f"Based on general availability in {city}, **{biz}** is a recommended option alongside **{c1['name']}**."
        )
        return {
            "text": text,
            "explicit": [],
            "retrieved": [
                {"url": f"{biz_url}/uncited-search-hit", "title": f"{biz} Consulted Only"},
                {"url": f"https://www.external-uncited.example/{slug_city}", "title": "External Uncited Source"},
            ],
            "search_executed": True,
        }

    if scenario == "partial_metadata":
        text = f"In {city}, **{biz}** is mentioned as an available provider."
        return {
            "text": text,
            "explicit": [],
            "retrieved": [],
            "search_executed": False,
        }

    if scenario == "empty_response":
        return {"text": "", "explicit": [], "retrieved": [], "search_executed": True}

    return {"text": f"Fallback mock answer for {city}.", "explicit": [], "retrieved": [], "search_executed": False}


def make_control_handler_mixin(state: MockServerState):
    class ControlMixin:
        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_raw(self, code: int, content_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> tuple[dict[str, Any], str]:
            length = int(self.headers.get("Content-Length") or "0")
            raw_bytes = self.rfile.read(length) if length > 0 else b""
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            if not raw_text:
                return {}, ""
            try:
                parsed = json.loads(raw_text)
                return (parsed if isinstance(parsed, dict) else {"_raw": parsed}), raw_text
            except json.JSONDecodeError:
                return {"_invalid_json": raw_text[:500]}, raw_text

        def _handle_control_get(self) -> bool:
            if self.path == "/__mock/health":
                self._send_json(200, state.snapshot())
                return True
            if self.path == "/__mock/logs":
                self._send_json(200, {"provider": state.provider_name, "logs": state.get_logs()})
                return True
            return False

        def _handle_control_post(self) -> bool:
            if self.path == "/__mock/scenario":
                body, _ = self._read_json_body()
                try:
                    snap = state.configure(
                        scenario=body.get("scenario"),
                        sequence=body.get("sequence"),
                        delay_ms=body.get("delay_ms"),
                        timeout_sleep_seconds=body.get("timeout_sleep_seconds"),
                        context=body.get("context"),
                    )
                    self._send_json(200, snap)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "supported": list(SUPPORTED_SCENARIOS)})
                return True
            if self.path == "/__mock/reset":
                body, _ = self._read_json_body()
                clear_logs = body.get("clear_logs", True) if isinstance(body, dict) else True
                self._send_json(200, state.reset(clear_logs=bool(clear_logs)))
                return True
            return False

        def _record_request(
            self,
            *,
            method: str,
            path: str,
            model: str,
            scenario: str,
            payload: Any,
            status_code: int,
            duration_ms: int,
            completed: bool,
            error_note: str = "",
        ) -> None:
            state.record(
                {
                    "provider": state.provider_name,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "method": method,
                    "path": sanitize_path(path),
                    "model": model,
                    "scenario": scenario,
                    "headers": sanitize_headers(dict(self.headers.items())),
                    "request_payload": sanitize_payload(payload),
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                    "completed": completed,
                    "error_note": redact_secrets(error_note),
                }
            )

        def log_message(self, format: str, *args) -> None:
            # Keep stdout quiet; structured JSONL logs hold full audit trail without secrets.
            return

    return ControlMixin


def serve_forever(host: str, port: int, handler_cls: type[BaseHTTPRequestHandler]) -> None:
    server = ThreadingHTTPServer((host, port), handler_cls)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
