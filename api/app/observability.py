"""Prometheus metrics and structlog configuration."""

from __future__ import annotations

import logging
import sys

import structlog
from prometheus_client import Counter, Histogram

HTTP_REQUESTS = Counter(
    "crs_http_requests_total", "HTTP requests", ["method", "route", "status"]
)
HTTP_LATENCY = Histogram(
    "crs_http_request_duration_seconds", "HTTP request latency (time to response headers)",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
REVIEWS = Counter("crs_reviews_total", "Reviews by terminal status", ["status", "provider"])
REVIEW_DURATION = Histogram(
    "crs_review_duration_seconds", "Wall time of a review run", ["provider"],
    buckets=(0.5, 1, 2.5, 5, 10, 20, 40, 80, 160, 320),
)
FINDINGS = Counter("crs_findings_total", "Findings reported", ["severity"])
LLM_TOKENS = Counter("crs_llm_tokens_total", "LLM tokens", ["kind"])
QUOTA_REJECTIONS = Counter("crs_quota_rejections_total", "Requests rejected by plan quota", ["metric"])
RATE_LIMITED = Counter("crs_rate_limited_total", "Requests rejected by the rate limiter", ["scope"])
WEBHOOK_EVENTS = Counter("crs_webhook_events_total", "Billing webhook events", ["result"])
TOOL_CALLS = Counter("crs_agent_tool_calls_total", "Agent tool calls", ["tool"])


def configure_logging(level: str = "INFO", json_logs: bool = False) -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level.upper())
    processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    renderer: structlog.types.Processor = (
        structlog.processors.JSONRenderer() if json_logs else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[*processors, renderer],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level.upper())),
        cache_logger_on_first_use=True,
    )


log = structlog.get_logger("crs")
