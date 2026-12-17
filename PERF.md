# Performance Notes

## Skip cold-payload decoding during graph traversal

`load_graph(..., load_payloads=False)` avoids base64-decoding payloads for
read-only node and neighbor queries. This benchmark isolates `load_graph`, the
shared loading step used by those queries; it does not include MCP transport or
CLI process startup.

### Measurement

Each run used a temporary `graph.json` containing 128 nodes, 127 edges, and
128 base64 payloads of 128 KiB each (16 MiB raw, about 21.3 MiB encoded).
After two warm-up loads, seven loads were timed with `time.perf_counter`.
The same graph structure and payload fixture were used before and after; the
file was OS-cache warm during timed samples.

| Version | Samples (ms) | Median | Range |
|---|---|---:|---:|
| Before, default payload loading | 27.36, 26.62, 25.80, 24.30, 24.39, 24.01, 24.12 | 24.39 ms | 24.01–27.36 ms |
| After, `load_payloads=False` | 13.16, 12.42, 12.68, 12.43, 12.24, 12.65, 12.41 | 12.43 ms | 12.24–13.16 ms |

Median load time fell by 49.0% (11.96 ms). The before and after sample ranges
do not overlap. These measurements are local microbenchmark results, not a CI
latency budget.

`json.loads` still reads and parses the full JSON document, including the
encoded payload strings. This change avoids only payload decoding and insertion
into the in-memory graph; separating hot and cold storage remains out of scope.
