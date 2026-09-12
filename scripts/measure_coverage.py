#!/usr/bin/env python3
"""Line coverage over the core packages, using only the stdlib (improvement spec #5).

CI measures coverage with pytest-cov and enforces `--cov-fail-under`; this script exists so
the floor can be re-derived in an environment where pytest-cov is not installable, and so
the number in .github/workflows/ci.yml is reproducible rather than asserted.

  python3 scripts/measure_coverage.py            # per-file + TOTAL
  python3 scripts/measure_coverage.py --min 60   # exit 1 below the floor

Note: `trace` counts executable lines slightly differently from coverage.py, so treat this
as a close approximation, not an identical number.
"""
import argparse
import os
import pathlib
import sys
import trace

import pytest
ROOT = pathlib.Path(__file__).resolve().parent.parent
PKGS = ("common", "edge", "central")

_ap = argparse.ArgumentParser()
_ap.add_argument("--min", type=float, default=None, help="fail below this percentage")
_args, EXTRA = _ap.parse_known_args()   # anything else is passed straight to pytest
os.chdir(ROOT)
t = trace.Trace(count=1, trace=0, ignoredirs=[sys.prefix, sys.exec_prefix])
t.runfunc(pytest.main, ["-q", "-p", "no:cacheprovider"] + EXTRA)
res = t.results()
covered = {}
for (fname, lineno), n in res.counts.items():
    covered.setdefault(os.path.abspath(fname), set()).add(lineno)
import trace as _t
total_exec = total_cov = 0
for pkg in PKGS:
    for f in sorted((ROOT / pkg).rglob("*.py")):
        src = f.read_text()
        lines = set(_t._find_executable_linenos(str(f)))
        c = covered.get(str(f), set()) & lines
        total_exec += len(lines); total_cov += len(c)
        print(f"{f.relative_to(ROOT)}: {len(c)}/{len(lines)}")
pct = 100 * total_cov / total_exec
print(f"TOTAL {total_cov}/{total_exec} = {pct:.1f}%")
if _args.min is not None and pct < _args.min:
    print(f"FAIL: below the {_args.min}% floor", file=sys.stderr)
    raise SystemExit(1)
