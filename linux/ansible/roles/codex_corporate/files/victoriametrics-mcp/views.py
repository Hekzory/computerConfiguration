"""Compact range summaries and private JSON files for local data processing."""

import json
import math

from client import MAX_POINTS, MAX_SERIES, MetricsError
from results import write_result

MAX_INLINE_BYTES = 4 * 1024


def query_result(result, *, summary=False):
    data = result["data"]
    if not isinstance(data, dict):
        raise MetricsError("VictoriaMetrics returned malformed query data.")
    kind, rows = data.get("resultType"), data.get("result")
    if kind not in {"vector", "matrix", "scalar", "string"} or not isinstance(rows, list):
        raise MetricsError("VictoriaMetrics returned an unsupported result type.")
    if kind in {"scalar", "string"}:
        if summary:
            raise MetricsError("VictoriaMetrics did not return a range matrix.")
        return result
    if len(rows) > MAX_SERIES:
        raise MetricsError("The query returned more than 500 series. Narrow the query or aggregate in MetricsQL.")
    if any(not isinstance(row, dict) for row in rows):
        raise MetricsError("VictoriaMetrics returned malformed series.")
    if kind == "matrix":
        try:
            points = sum(len(row["values"]) for row in rows)
        except (KeyError, TypeError) as exc:
            raise MetricsError("VictoriaMetrics returned malformed range points.") from exc
        if points > MAX_POINTS:
            raise MetricsError("The query returned more than 100000 points. Increase step_seconds or narrow the query.")
    if summary:
        if kind != "matrix":
            raise MetricsError("VictoriaMetrics did not return a range matrix.")
        result = {**result, "view": "summary", "data": {**data, "result": [summarize(row) for row in rows]}}
    return result


def summarize(row):
    points = row["values"]
    low = high = None
    low_value = high_value = 0.0
    finite_count = 0
    try:
        for point in points:
            _, raw_value = point
            value = float(raw_value)
            if not math.isfinite(value):
                continue
            finite_count += 1
            if low is None or value < low_value:
                low, low_value = point, value
            if high is None or value >= high_value:
                high, high_value = point, value
    except (TypeError, ValueError, OverflowError) as exc:
        raise MetricsError("VictoriaMetrics returned invalid range points.") from exc
    return {
        "metric": row.get("metric", {}),
        "summary": {
            "points": len(points), "finite_points": finite_count,
            "first": points[0] if points else None, "last": points[-1] if points else None,
            "min": low, "max": high,
        },
    }


def discovery_result(result, limit):
    data = result["data"]
    if data is None:
        data = []
    if not isinstance(data, list):
        raise MetricsError("VictoriaMetrics returned malformed discovery data.")
    return {**result, "data": data[:limit], "limit_reached": len(data) >= limit}


def deliver(result, delivery):
    try:
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise MetricsError("VictoriaMetrics returned invalid result values.") from exc
    if delivery != "file" and len(payload) <= MAX_INLINE_BYTES:
        return result
    if delivery == "inline":
        raise MetricsError("Inline result exceeds 4 KiB. Use delivery=file or narrow the request.")
    path = write_result(payload)
    receipt = {"status": result["status"], "file": str(path), "bytes": len(payload)}
    for key in ("isPartial", "limit_reached", "view"):
        if key in result:
            receipt[key] = result[key]
    return receipt
