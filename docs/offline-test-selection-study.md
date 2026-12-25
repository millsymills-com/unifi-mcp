# Offline test selection study

A one-file mapping for Protect live-view tools missed five full-suite failures
after a synthetic tool rename. The focused run found the direct registration
failure. Tests for the shared inventory and generated schema matrix found the
other failures. Keep using the full offline unit and property suite.

## Method

The experiment used the lockfile at
`8286b074d6f50db76bd769bf5a0328d587293939`, Python 3.13.9, and pytest 9.1.1
on arm64 macOS. The clean suite ran 2,469 tests successfully before any edit.

The scratch selector mapped a change to
`src/unifi_mcp/tools/protect/liveviews.py` to
`tests/unit/tools/test_protect_reads.py`. It also selected newly added regular
`test_*.py` files in `tests/unit/` or `tests/property/`. A deleted, shared,
unmapped, ambiguous, stale, or non-Python path sent the entire edit to the full
suite. Every run recorded its paths, reason, collected and executed node IDs,
failed node IDs, collection errors, and exit status.

Before timing edits, the experiment set three requirements for keeping the
shortcut. It had to miss zero full-suite failures and pass the routing
controls, run the eligible edits at least twice as fast, and cut total wall
time across the mix by at least 20%. The nine cases had equal weight. The
clean run took 60.14 seconds, so the experiment used one serial pair per edit
in alternating order to fit the timebox. The timing starts before path
selection and includes Git inventory, pytest startup, collection, and
fallback. Both modes used the same `not integration` marker and fixed
Hypothesis seed. Both ran without fail-fast, pytest cache, or coverage.

## Results

| Edit | Selection reason | Called full / candidate | Omitted / extra calls | Failed full / candidate | Missed failures | Seconds full / candidate |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Mapped tool rename | mapped source | 2,469 / 18 | 2,451 / 0 | 6 / 1 | 5 | 57.38 / 2.15 |
| Mapped module docstring | mapped source | 2,469 / 18 | 2,451 / 0 | 0 / 0 | 0 | 58.04 / 2.15 |
| Added passing test | new offline test | 2,470 / 1 | 2,469 / 0 | 0 / 0 | 0 | 56.88 / 1.62 |
| Added failing test | new offline test | 2,470 / 1 | 2,469 / 0 | 1 / 1 | 0 | 56.21 / 1.50 |
| Removed smoke test | deleted tests/unit/test_version.py | 2,468 / 2,468 | 0 / 0 | 0 / 0 | 0 | 56.97 / 55.16 |
| Shared helper | unmapped or ambiguous Python change src/unifi_mcp/tools/_common.py | 2,469 / 2,469 | 0 / 0 | 223 / 223 | 0 | 56.12 / 56.89 |
| Contributor docs | non-Python CONTRIBUTING.md | 2,469 / 2,469 | 0 / 0 | 1 / 1 | 0 | 51.96 / 52.00 |
| Mapped rename and docs | non-Python CONTRIBUTING.md | 2,469 / 2,469 | 0 / 0 | 7 / 7 | 0 | 56.15 / 56.65 |
| Unmapped Python | unmapped or ambiguous Python change tests/unit/test_version.py | 2,469 / 2,469 | 0 / 0 | 0 / 0 | 0 | 56.05 / 54.37 |

The four eligible edits took 7.4 seconds with selection and 228.5 seconds
with the full suite, a 30.8x speedup. The whole mix took 282.5 seconds
with selection and 505.8 seconds with the full suite (44.1% less time).
The missing failure IDs rule out keeping the shortcut.

The rename produced six failures in the full suite and one in the focused
run. Both exited 1. The focused run missed these full-suite node IDs.

- `tests/unit/test_audit_inventory.py::TestReadonlyHidesEveryWriteTool::test_every_tool_carries_the_unifi_namespace`
- `tests/unit/test_schema_matrix.py::TestMatrixMatchesLiveSchemas::test_doc_is_byte_for_byte_current`
- `tests/unit/test_schema_matrix.py::TestMatrixMatchesLiveSchemas::test_every_tool_has_a_row`
- `tests/unit/test_tool_inventory.py::TestLiveCountMatchesConstant::test_per_namespace`
- `tests/unit/test_tool_inventory.py::TestLiveCountMatchesConstant::test_per_namespace_read_write_split`

The documentation edit removed the simulated transport command from
`CONTRIBUTING.md`. Its failure came from
`test_offline_command_is_documented[CONTRIBUTING.md]`, which reads the document
directly. The mixed edit exercised the same failure alongside the five
cross-module failures and the direct registration failure.

A clean diff and a dangling test-path symlink both fell back and ran the
same 2,469 nodes as the baseline. A stale mapped target fell back and ran
2,451 nodes after its file was removed. The empty module exited 5 and the
syntax error exited 2. Neither executed a test body.

The timings describe one warm checkout and an assumed edit mix. A fallback
match checks dispatch because both runs execute the full suite. New files
can affect collection or shared fixtures, and a single paired run per edit
gives no estimate of timing variance.

## Reproduce the missed failures

In a fresh disposable clone at the recorded base, install with
`uv sync --locked --extra dev`. Rename just the Python function
`unifi_protect_list_liveviews` to `synthetic_list_liveviews` in
`src/unifi_mcp/tools/protect/liveviews.py`. Run both commands on that synthetic
edit. The short summaries list failed node IDs.

```bash
.venv/bin/python -m pytest -q -p no:cacheprovider \
  -o 'addopts=--strict-markers --strict-config' --hypothesis-seed=634 \
  -m 'not integration' tests/unit/tools/test_protect_reads.py

.venv/bin/python -m pytest -q -p no:cacheprovider \
  -o 'addopts=--strict-markers --strict-config' --hypothesis-seed=634 \
  -m 'not integration' tests/unit/ tests/property/
```

The repository keeps its existing [full-suite contributor
command](../CONTRIBUTING.md#local-quality-gates) and [branch coverage
gate](../.github/workflows/ci.yml).
