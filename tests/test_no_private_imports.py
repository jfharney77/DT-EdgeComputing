"""Guardrail (spec 11 / spec 12 R5): no module imports a `_`-private name from another package.

Keeps the shared core the single public surface — nobody reaches into another package's
internals via `from other.mod import _thing`.
"""
import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
PACKAGES = {"common", "edge", "central", "twin", "sim", "experiments", "finetune"}


def _top_package(path: pathlib.Path) -> str:
    return path.relative_to(ROOT).parts[0]


def test_no_cross_package_private_imports():
    offenders = []
    for py in ROOT.rglob("*.py"):
        parts = py.relative_to(ROOT).parts
        if parts[0] not in PACKAGES or "cv_export.py" in parts:  # vendored copy exempt
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                other = node.module.split(".")[0]
                if other in PACKAGES and other != parts[0]:
                    for alias in node.names:
                        if alias.name.startswith("_"):
                            offenders.append(f"{py.relative_to(ROOT)}: from {node.module} import {alias.name}")
    assert not offenders, "cross-package private imports:\n" + "\n".join(offenders)
