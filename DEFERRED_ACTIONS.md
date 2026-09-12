# Deferred actions

The improvement spec (`IMPROVEMENT_SPEC_2026-09-11.md`) was implemented under a
**"stage, don't destroy"** rule: nothing irreversible was done. Everything the spec asks
for that would delete, overwrite, or reach outside this project is listed here with the
exact command to do it and what to check first.

Nothing below is required for the code to work — the new paths are live, the old files are
merely superseded.

---

## 1. Delete the four superseded use-case documents

**What.** Remove `USE_CASE.md`, `USE_CASEalt.md`, `USE_CASE_2.md`, `USE_CASE_2alt.md`.

**Why the spec wants it.** Improvement #4: "Reduce the four Markdown files to one
`USE_CASES.md`". They restate one architecture with different nouns and had already
drifted — `USE_CASE.md`'s sensor table lists `inlet_pressure, outlet_pressure, oil_temp,
flow_rate` for the pump but no `bearing_env` for the mill, and the smart-home documents
predate the spec-15 realism sensors. The generated `USE_CASES.md` derives sensors and
failure modes from the sim configs and `sim/faults.py`, so it cannot drift.

**Check first.**
- `grep -rn "USE_CASE\(alt\|_2\|_2alt\)\?\.md" --include='*.md' --include='*.py' --include='*.yaml' .`
  should return only `CLAUDE.md` / `AGENTS.md` / `specs/` references you are willing to update.
- Open `USE_CASES.md` and confirm every narrative point you care about survived; the
  fine-tune sections came from the `*alt.md` pair and are now `finetune:` blocks in
  `config/scenarios/*.yaml`.
- Anything genuinely missing should be added to the scenario YAML's `narrative:` or
  `finetune:` block first, then re-render.

**Commands.**
```bash
git rm USE_CASE.md USE_CASEalt.md USE_CASE_2.md USE_CASE_2alt.md
# then drop the stale pointers:
#   - the note under "Two domains" in README.md
#   - the USE_CASE*.md lines in CLAUDE.md and AGENTS.md
python3 scripts/render_use_cases.py --check     # confirm USE_CASES.md is current
python3 -m pytest -q
git commit -m "Remove use-case documents superseded by USE_CASES.md"
```

---

## 2. Delete `config/usecases.yaml`

**What.** Remove the old use-case registry.

**Why the spec wants it.** Improvement #4 moves the registry into `config/scenarios/`.
Nothing in `sim/`, `edge/`, `central/`, `twin/` or the dashboard reads `usecases.yaml` any
more — `common/scenarios.py` builds the same registry shape from the scenario directory.

**Check first.**
- `grep -rn "usecases.yaml" --include='*.py' --include='*.yml' --include='*.md' .` — the
  remaining hits are `common/scenarios.py` (the deliberate `_legacy()` fallback for a
  checkout without `config/scenarios/`) and `tests/test_spec16.py:170`.
- Decide whether to keep the fallback. If you delete the file, also delete
  `common.scenarios._legacy` and the `LEGACY_REGISTRY` constant, and update
  `tests/test_spec16.py` to read `scenarios.registry()`.

**Commands.**
```bash
grep -rn "usecases.yaml" --include='*.py' .
git rm config/usecases.yaml
# edit common/scenarios.py (drop _legacy + LEGACY_REGISTRY) and tests/test_spec16.py
python3 -m pytest -q
git commit -m "Remove config/usecases.yaml, superseded by config/scenarios/"
```

---

## 3. Re-vendor `common/cv_export.py` from the upstream project

**What.** `tests/test_cv_export_vendored.py` fails. `common/cv_export.py` is a vendored
copy of `/home/john/fable5/context_window/cv_export.py`, and **upstream changed during this
session** (it gained a `SCHEMA_VERSION` constant and a schema-compatibility check — roughly
77 added lines). Re-vendoring means overwriting a file in this project from another
project's file.

**Why it is deferred.** This failure is **pre-existing and not caused by the spec work** —
it reproduces on the `baseline before improvement spec` commit. Fixing it means overwriting
`common/cv_export.py` wholesale with content from a directory this task must not touch or
depend on, and the new upstream adds a schema-version contract whose effect on
`common/cv_export.export_state` callers has not been reviewed here.

**Check first.**
- `diff common/cv_export.py /home/john/fable5/context_window/cv_export.py`
- Confirm the other project is at a commit you want to pin to
  (`git -C /home/john/fable5/context_window log --oneline -1`).
- Read the new `SCHEMA_VERSION` handling and confirm `twin/cv_states/*.json` written by
  `edge/slm.py:make_cv_writer` is still readable by the viewer.

**Commands.**
```bash
diff common/cv_export.py /home/john/fable5/context_window/cv_export.py
cp /home/john/fable5/context_window/cv_export.py common/cv_export.py
python3 -m pytest tests/test_cv_export_vendored.py -q
git commit -am "Re-vendor common/cv_export.py from context_window"
```

---

## 4. Rotate the demo dashboard token

**What.** `docker-compose.yml` and `docker-compose.home.yml` now set
`DASHBOARD_TOKEN: ${DASHBOARD_TOKEN:-dt-edge-demo}`.

**Why.** The dashboard previously bound `127.0.0.1` inside its container, which made the
published `:8077` unreachable — a latent Compose bug. Binding `0.0.0.0` fixes it but means
a token is required (spec 16 R4), so the demo stack ships a well-known default. It is a
*demo* credential, deliberately not secret, and it is not rotated here because rotating
credentials is out of scope for this task.

**Check first.** Whether anyone is running this stack anywhere reachable.

**Commands.**
```bash
export DASHBOARD_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(24))')"
docker compose up -d
echo "open http://localhost:8077/?token=$DASHBOARD_TOKEN"
```

---

## 5. Prune old experiment result directories

**What.** `experiments/run_scenarios.py` writes a timestamped directory per run.
`.gitignore` versions only `experiments/results/baseline/`, so the rest accumulate locally.

**Why it is deferred.** Deleting generated data is still deleting; and `--diff` against an
older run is the point of keeping them.

**Check first.** That nothing you still want to compare against is in the list, and that
you are not about to delete `baseline/`.

**Commands.**
```bash
ls -1 experiments/results/
find experiments/results -mindepth 1 -maxdepth 1 -type d ! -name baseline -mtime +30 -print
# then, once you are happy with that list:
find experiments/results -mindepth 1 -maxdepth 1 -type d ! -name baseline -mtime +30 -exec rm -rf {} +
```

---

## 6. Raise the CI coverage floor to the real pytest-cov number

**What.** `.github/workflows/ci.yml` sets `COVERAGE_FLOOR: "60"`.

**Why it is provisional.** `ruff`, `mypy` and `pytest-cov` could not be installed in the
environment where this work was done (PEP 668 blocked `pip install`), so the floor was
derived with the stdlib `trace` module instead: `scripts/measure_coverage.py` measured
**1182/1823 = 64.8%** over `common/`, `edge/` and `central/`. `coverage.py` counts
executable lines slightly differently, so the gate was set below the measurement rather
than at it.

**Check first.** The first green `unit` job's `term-missing` report — that is the real
number.

**Commands.**
```bash
# after the first CI run, from its coverage summary:
sed -i 's/COVERAGE_FLOOR: "60"/COVERAGE_FLOOR: "<real number, rounded down>"/' .github/workflows/ci.yml
git commit -am "Raise the coverage floor to the measured CI number"
```
