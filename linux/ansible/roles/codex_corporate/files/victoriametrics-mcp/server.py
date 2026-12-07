"""Scoped reads from VictoriaMetrics over stdio."""

import logging
from typing import Annotated, Any, Literal

from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from client import (
    EXTRA_SCOPE_KEYS,
    MAX_POINTS_PER_SERIES,
    SCOPE_KEYS,
    Client,
    MetricsError,
    discovery_params,
    label_route,
    range_params,
    timestamp,
)
from results import expire_results
from views import MAX_INLINE_BYTES, deliver, discovery_result, query_result

mcp = MCPServer("victoriametrics", subscriptions=False, log_level="WARNING",
                cache_hints={"tools/list": CacheHint(ttl_ms=300_000, scope="private")})
read = ToolAnnotations(read_only_hint=True, open_world_hint=False)
client = Client()
Json = dict[str, Any]
Scope = Annotated[dict[str, str], Field(
    min_length=1,
    max_length=8,
    description=f"Use exact values. Include at least one of {', '.join(sorted(SCOPE_KEYS))}. "
                f"You can also include {', '.join(sorted(EXTRA_SCOPE_KEYS))}. "
                "Put other labels in the query or match selectors.",
)]
Expression = Annotated[str, Field(min_length=1, max_length=8192)]
Timestamp = Annotated[str, Field(min_length=1, max_length=40)] | int
Step = Annotated[int, Field(
    ge=1,
    le=86400,
    description=f"Step in seconds. Choose a step that yields at most {MAX_POINTS_PER_SERIES} points "
                "per series, counting the first point. Increase the step for longer ranges.",
)]
DEFAULT_TIMEOUT_SECONDS = 8
MAX_TIMEOUT_SECONDS = 10
Timeout = Annotated[int, Field(
    ge=1,
    le=MAX_TIMEOUT_SECONDS,
    description=f"Query time budget in seconds from 1 to {MAX_TIMEOUT_SECONDS}. "
                f"Omit for the {DEFAULT_TIMEOUT_SECONDS}-second default.",
)]
Selectors = Annotated[tuple[Annotated[str, Field(min_length=1, max_length=2048)], ...], Field(max_length=8)]
Limit = Annotated[int, Field(ge=1, le=500)]
Profile = Annotated[str, Field(min_length=1, max_length=64)] | None
Delivery = Annotated[Literal["auto", "inline", "file"], Field(
    description=f"Use auto (default) to return a file when the result exceeds {MAX_INLINE_BYTES // 1024} KiB. "
                "Use file to always return a local JSON file. Use inline only for small results.",
)]


@mcp.tool(annotations=read)
def query(query: Expression, scope: Scope, *, time: Timestamp | None = None, profile: Profile = None,
          timeout_seconds: Timeout = DEFAULT_TIMEOUT_SECONDS, delivery: Delivery = "auto", nocache: bool = False,
          deny_partial_response: bool = False) -> Json:
    """Run instant MetricsQL. Scope uses exact values (e.g. cloud_namespace or mesh_cluster).
    Use delivery=file for jq. nocache bypasses MCP and VictoriaMetrics caching.
    deny_partial_response requires a complete result."""
    params = [("query", query), ("timeout", f"{timeout_seconds}s")]
    if time is not None:
        params.append(("time", timestamp(time).isoformat()))
    result = client.get("query", profile=profile, scope=scope, params=params, cacheable=time is not None,
                        nocache=nocache, deny_partial_response=deny_partial_response)
    return deliver(query_result(result), delivery)


@mcp.tool(annotations=read)
def query_range(query: Expression, scope: Scope, start: Timestamp, end: Timestamp, step_seconds: Step, *,
                view: Literal["summary", "points"] = "summary", profile: Profile = None,
                timeout_seconds: Timeout = DEFAULT_TIMEOUT_SECONDS, delivery: Delivery = "auto", nocache: bool = False,
                deny_partial_response: bool = False) -> Json:
    """Read a range with an exact scope. Summary returns first/last points and extrema per series.
    Select view=points for the standard matrix. Use delivery=file for jq. nocache bypasses
    MCP and VictoriaMetrics caching. deny_partial_response requires a complete result."""
    params = [("query", query), ("timeout", f"{timeout_seconds}s"), *range_params(start, end, step_seconds)]
    result = client.get("query_range", profile=profile, scope=scope, params=params, cacheable=True,
                        nocache=nocache, deny_partial_response=deny_partial_response)
    return deliver(query_result(result, summary=view == "summary"), delivery)


def discover(route, scope, match, start, end, limit, profile, delivery):
    params = discovery_params(start, end, match, limit)
    result = client.get(route, profile=profile, scope=scope, params=params,
                        cacheable=start is not None and end is not None)
    return deliver(discovery_result(result, limit), delivery)


@mcp.tool(annotations=read)
def labels(scope: Scope, *, match: Selectors = (), start: Timestamp | None = None, end: Timestamp | None = None,
           limit: Limit = 50, profile: Profile = None, delivery: Delivery = "auto") -> Json:
    """List label names in scope. Pass metric selectors in match and a time window if needed."""
    return discover("labels", scope, match, start, end, limit, profile, delivery)


@mcp.tool(annotations=read)
def label_values(label: Annotated[str, Field(min_length=1, max_length=256)], scope: Scope, *,
                 match: Selectors = (), start: Timestamp | None = None, end: Timestamp | None = None,
                 limit: Limit = 50, profile: Profile = None, delivery: Delivery = "auto") -> Json:
    """List values of a label in scope. Use __name__ for metric names."""
    return discover(label_route(label), scope, match, start, end, limit, profile, delivery)


@mcp.tool(annotations=read)
def series(scope: Scope, match: Selectors, *, start: Timestamp | None = None, end: Timestamp | None = None,
           limit: Limit = 50, profile: Profile = None, delivery: Delivery = "auto") -> Json:
    """Find series by one or more metric selectors. Each match is scoped.
    Use delivery=file to inspect the series labels with jq."""
    if not match:
        raise MetricsError("Pass at least one metric selector in match.")
    return discover("series", scope, match, start, end, limit, profile, delivery)


if __name__ == "__main__":
    try:
        expire_results()
    except (OSError, MetricsError):
        logging.getLogger(__name__).warning("Could not clean the local VictoriaMetrics result cache.")
    try:
        mcp.run(transport="stdio")
    finally:
        client.close()
