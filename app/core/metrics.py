"""Thread-safe Prometheus-compatible metrics registry (zero extra dependencies)."""
from __future__ import annotations

import threading
from collections import defaultdict


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_sum: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_count: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._help: dict[str, tuple[str, str]] = {}

    def _register(self, name: str, metric_type: str, help_text: str) -> None:
        if name not in self._help:
            self._help[name] = (metric_type, help_text)

    @staticmethod
    def _label_key(labels: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
        if not labels:
            return ()
        return tuple(sorted((str(k), str(v)) for k, v in labels.items()))

    def inc(self, name: str, amount: float = 1.0, labels: dict[str, str] | None = None, help_text: str = "") -> None:
        with self._lock:
            self._register(name, "counter", help_text)
            self._counters[(name, self._label_key(labels))] += amount

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None, help_text: str = "") -> None:
        with self._lock:
            self._register(name, "gauge", help_text)
            self._gauges[(name, self._label_key(labels))] = value

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None, help_text: str = "") -> None:
        with self._lock:
            self._register(name, "summary", help_text)
            key = (name, self._label_key(labels))
            self._hist_sum[key] += float(value)
            self._hist_count[key] += 1

    @staticmethod
    def _fmt_labels(label_key: tuple[tuple[str, str], ...]) -> str:
        if not label_key:
            return ""
        parts = []
        for k, v in label_key:
            escaped = v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            parts.append(f'{k}="{escaped}"')
        return "{" + ",".join(parts) + "}"

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            emitted_headers: set[str] = set()

            def header(name: str) -> None:
                if name not in emitted_headers:
                    mtype, htext = self._help.get(name, ("gauge", ""))
                    if htext:
                        lines.append(f"# HELP {name} {htext}")
                    lines.append(f"# TYPE {name} {mtype}")
                    emitted_headers.add(name)

            for (name, lk), val in sorted(self._counters.items()):
                header(name)
                lines.append(f"{name}{self._fmt_labels(lk)} {val}")
            for (name, lk), val in sorted(self._gauges.items()):
                header(name)
                lines.append(f"{name}{self._fmt_labels(lk)} {val}")
            for (name, lk), total in sorted(self._hist_sum.items()):
                header(name)
                cnt = self._hist_count[(name, lk)]
                lines.append(f"{name}_sum{self._fmt_labels(lk)} {total:.6f}")
                lines.append(f"{name}_count{self._fmt_labels(lk)} {cnt}")
        return "\n".join(lines) + ("\n" if lines else "")

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "counters": {f"{n}{self._fmt_labels(lk)}": v for (n, lk), v in self._counters.items()},
                "gauges": {f"{n}{self._fmt_labels(lk)}": v for (n, lk), v in self._gauges.items()},
                "summaries": {
                    f"{n}{self._fmt_labels(lk)}": {
                        "count": self._hist_count[(n, lk)],
                        "sum": round(s, 4),
                        "avg": round(s / self._hist_count[(n, lk)], 4) if self._hist_count[(n, lk)] else 0.0,
                    }
                    for (n, lk), s in self._hist_sum.items()
                },
            }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._hist_sum.clear()
            self._hist_count.clear()


metrics = MetricsRegistry()


def record_evaluation_started() -> None:
    metrics.inc("mrds_evaluations_total", labels={"event": "started"}, help_text="Total evaluation lifecycle events")


def record_evaluation_completed(decision: str, duration_s: float, avg_latency_ms: float | None = None) -> None:
    metrics.inc("mrds_evaluations_total", labels={"event": "completed"}, help_text="Total evaluation lifecycle events")
    metrics.inc(
        "mrds_release_decisions_total",
        labels={"decision": decision},
        help_text="Release decisions produced by evaluations",
    )
    metrics.observe(
        "mrds_evaluation_duration_seconds",
        duration_s,
        help_text="End-to-end evaluation duration in seconds",
    )
    if avg_latency_ms is not None:
        metrics.observe(
            "mrds_case_latency_ms",
            avg_latency_ms,
            help_text="Average candidate request latency per evaluation in milliseconds",
        )


def record_evaluation_failed(reason: str = "infra_error") -> None:
    metrics.inc("mrds_evaluations_failed_total", labels={"reason": reason}, help_text="Total failed evaluations")


def record_container_startup(duration_s: float) -> None:
    metrics.observe(
        "mrds_container_startup_seconds",
        duration_s,
        help_text="Container start + health readiness duration in seconds",
    )
