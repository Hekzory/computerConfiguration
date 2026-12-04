# Mesh query patterns

Supply a narrow tool `scope` with the examples. Use `consul_destination_service` for the destination. Use `envoy_cluster_name` only after verifying its label values. A peered or external route may use a different destination label. Use scoped `label_values` to find the name before widening the search.

## Check current routes before reading traffic

For an external or peered service, first list `consul_destination_service` values with `label_values`. Scope discovery to the caller and mesh cluster where possible. Use a `match` selector for the expected service family, including variants used for external routes or individual DCs. Choose the returned destination names for the traffic query, or group by `consul_destination_service` to see which variant carries traffic.

Keep zeros visible in the first query. An expression filtered with `> 0` hides them. If `envoy_cluster_upstream_rq_completed` is empty or zero where traffic is expected, check `envoy_cluster_upstream_rq_total` separately for the same route and caller. Confirm a route known to carry traffic before concluding there is none.

- Traffic by caller: `topk(20, sum by (consul_source_service) (rate(envoy_cluster_upstream_rq_completed[5m])))`.
- Traffic change: use `sum(rate(envoy_cluster_upstream_rq_completed[10m]))` with `query_range`. For a long overview, 30 days at a six-hour step gives 121 points. Narrow the window and step around a change before reporting its time.
- 5xx fraction: `sum(rate(envoy_cluster_upstream_rq_xx{envoy_response_code_class="5"}[5m])) / sum(rate(envoy_cluster_upstream_rq_xx[5m]))`. Check the denominator and coverage before interpreting an empty result.
- p99 latency: `histogram_quantile(0.99, sum by (le) (rate(envoy_cluster_upstream_rq_time_bucket[5m])))`. Envoy emits these buckets in milliseconds. For a large histogram, narrow the scope by source service or DC.
- Healthy and known endpoints: compare `max(envoy_cluster_membership_healthy)` with `max(envoy_cluster_membership_total)`. Keep the grouping labels when comparing sources, subsets or DCs.
- 503s: compare the rates of `envoy_cluster_upstream_cx_destroy_remote_with_active_rq`, `envoy_cluster_upstream_rq_pending_overflow` and `envoy_cluster_upstream_rq_timeout` with request rate and check `envoy_cluster_circuit_breakers_default_cx_open` on the caller side.
