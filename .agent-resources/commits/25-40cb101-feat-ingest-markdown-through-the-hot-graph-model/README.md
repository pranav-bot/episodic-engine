# Commit 25: `40cb101` — feat: ingest Markdown through the hot graph model

- **Full Hash:** `40cb10191e335c256f851a00503334e5ea32bc77`
- **Date:** 2026-10-27
- **Author:** Pranav Advani

## Context / Commit Message

Store fingerprint nodes and file payloads separately, and let each heading link with a chosen edge type instead of a handwritten id.

Co-authored-by: Cursor <cursoragent@cursor.com>

## Files Changed

- `M` `src/episodic/cli/main.py`
- `M` `src/episodic/graph.py`
- `M` `src/episodic/ingest/markdown_node.py`
- `A` `src/episodic/model/document.py`
- `M` `tests/integration/test_cli_help.py`
- `M` `tests/integration/test_graph_creation.py`
- `M` `tests/integration/test_markdown_node.py`

## Diffstat

```text
src/episodic/cli/main.py                 | 124 ++++++++++++++++++++--------
 src/episodic/graph.py                    |  35 ++++----
 src/episodic/ingest/markdown_node.py     | 127 ++++++++++++++++++-----------
 src/episodic/model/document.py           | 135 +++++++++++++++++++++++++++++++
 tests/integration/test_cli_help.py       |  60 ++++++++++++--
 tests/integration/test_graph_creation.py |   5 +-
 tests/integration/test_markdown_node.py  | 122 +++++++++++++---------------
 7 files changed, 434 insertions(+), 174 deletions(-)
```
