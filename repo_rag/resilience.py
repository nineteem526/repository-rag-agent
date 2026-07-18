"""Production-oriented resilience and telemetry for repository retrieval."""

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import threading
import time


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


class EmbeddingCircuitBreaker:
    def __init__(self, failure_threshold=2, cooldown_seconds=30, clock=None):
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._state = "closed"
        self._consecutive_failures = 0
        self._opened_at = None
        self._last_error_type = ""

    def before_call(self):
        with self._lock:
            if self._state == "closed":
                return True
            if self._state == "half_open":
                return False
            elapsed = self.clock() - self._opened_at
            if elapsed < self.cooldown_seconds:
                return False
            self._state = "half_open"
            return True

    def record_success(self):
        with self._lock:
            self._state = "closed"
            self._consecutive_failures = 0
            self._opened_at = None
            self._last_error_type = ""

    def record_failure(self, error):
        with self._lock:
            self._consecutive_failures += 1
            self._last_error_type = type(error).__name__
            if self._state == "half_open" or self._consecutive_failures >= self.failure_threshold:
                self._state = "open"
                self._opened_at = self.clock()

    def snapshot(self):
        with self._lock:
            remaining = 0.0
            if self._state == "open" and self._opened_at is not None:
                elapsed = self.clock() - self._opened_at
                remaining = max(0.0, self.cooldown_seconds - elapsed)
            return {
                "state": self._state,
                "failure_threshold": self.failure_threshold,
                "consecutive_failures": self._consecutive_failures,
                "cooldown_remaining_ms": round(remaining * 1000, 3),
                "last_error_type": self._last_error_type,
            }


class RetrievalTelemetry:
    SCHEMA_VERSION = 1

    def __init__(self, index_dir):
        self.index_dir = Path(index_dir)
        self.events_path = self.index_dir / "retrieval-events.jsonl"
        self.metrics_path = self.index_dir / "retrieval-metrics.json"
        self._lock = threading.Lock()
        self._metrics = self._load_metrics()

    @staticmethod
    def _default_metrics():
        return {
            "schema_version": RetrievalTelemetry.SCHEMA_VERSION,
            "total_searches": 0,
            "successful_searches": 0,
            "degraded_searches": 0,
            "failed_searches": 0,
            "busy_rejections": 0,
            "fallback_count": 0,
            "total_latency_ms": 0.0,
            "max_latency_ms": 0.0,
            "last_event": {},
            "updated_at": "",
        }

    def _load_metrics(self):
        if not self.metrics_path.exists():
            return self._default_metrics()
        try:
            loaded = json.loads(self.metrics_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._default_metrics()
        metrics = self._default_metrics()
        metrics.update(loaded)
        return metrics

    def record(self, event):
        payload = {"created_at": _utc_now(), **dict(event)}
        with self._lock:
            self.index_dir.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, sort_keys=True, ensure_ascii=True))
                handle.write("\n")
            self._update_metrics(payload)
            self._write_metrics_atomic()
        return payload

    def _update_metrics(self, event):
        if event.get("operation") == "search":
            self._metrics["total_searches"] += 1
            status = event.get("status")
            if status in {"ok", "degraded"}:
                self._metrics["successful_searches"] += 1
            if status == "degraded":
                self._metrics["degraded_searches"] += 1
            if status == "error":
                self._metrics["failed_searches"] += 1
            if status == "rejected" and event.get("error_code") == "repository_retrieval_busy":
                self._metrics["busy_rejections"] += 1
            if event.get("fallback_used"):
                self._metrics["fallback_count"] += 1
            latency = float(event.get("duration_ms", 0.0))
            self._metrics["total_latency_ms"] += latency
            self._metrics["max_latency_ms"] = max(self._metrics["max_latency_ms"], latency)
        self._metrics["last_event"] = event
        self._metrics["updated_at"] = _utc_now()

    def _write_metrics_atomic(self):
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            delete=False,
            dir=str(self.index_dir),
            prefix=self.metrics_path.name + ".",
            suffix=".tmp",
        ) as handle:
            json.dump(self._metrics, handle, indent=2, sort_keys=True)
            handle.write("\n")
            temp_name = handle.name
        Path(temp_name).replace(self.metrics_path)

    def snapshot(self):
        with self._lock:
            metrics = dict(self._metrics)
            total = int(metrics.get("total_searches", 0))
            total_latency = float(metrics.pop("total_latency_ms", 0.0))
            metrics["average_latency_ms"] = round(total_latency / total, 3) if total else 0.0
            metrics["max_latency_ms"] = round(float(metrics.get("max_latency_ms", 0.0)), 3)
            return metrics
