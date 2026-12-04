---
name: victoriametrics
description: Read production VictoriaMetrics through MCP for service traffic, errors, latency, timeouts, healthy endpoints and mesh dependency history. Use for PromQL or MetricsQL, time ranges and discovering metrics or labels.
---

Use the victoriametrics MCP. If present, read `~/.config/victoriametrics/workflow.md` for private profile names, labels and conventions. Give each call a narrow, exact `scope`, such as `{"cloud_namespace":"<namespace>","cloud_service":"<service>"}`. For mesh traffic, use the destination service and mesh cluster where known. Profile names select configured VictoriaMetrics endpoints.

Use `query` for an instant value or a PromQL aggregate, `query_range` for history, and `label_values` with `label="__name__"` to find metrics. Discovery accepts a list of `match` selectors plus a time window and limit. Scope and selectors apply together. A result at the discovery limit may omit other values.

Start range queries with `view="summary"` for first and last points, extrema and their timestamps. Use `view="points"` with a step appropriate to the question for a change time or graph. Timestamps are Unix seconds or RFC 3339 with a timezone. Treat a series of zero values, an empty result and `isPartial: true` separately. Set `deny_partial_response=true` when the decision requires complete cluster data. Use `nocache=true` when verifying a result that may be stale. Omit `timeout_seconds` for ordinary queries. If VictoriaMetrics hits its sample scan limit, shorten the MetricsQL lookback or narrow the selectors by caller or DC.

Use `delivery="file"` to inspect data with local `jq`. Auto delivery also returns a local file for larger results. For example, `jq -r '.data.result[] | [.metric.consul_source_service, .value[1]] | @tsv' "$result_file"` reads a caller breakdown from the returned file. Range points use `.data.result[].values[]` and discovery uses `.data[]`. Read only the fields and rows needed. The result cache keeps files for up to three days between cleanups. Copy a result to the workspace to keep it longer. Widen a step, narrow a selector or choose a configured narrower profile when the server reports a budget or timeout.

For mesh query patterns and checks when expected traffic is absent, read [recipes.md](recipes.md).
