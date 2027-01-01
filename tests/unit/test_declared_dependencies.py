import ast
import pathlib
import tomllib
from importlib.metadata import version

ROOT = pathlib.Path(__file__).resolve().parents[2]

IMPORT_TO_DIST = {
    "mcp": "mcp",
    "pydantic": "pydantic",
    "starlette": "starlette",
    "typer": "typer",
    "typing_extensions": "typing-extensions",
}


def _direct_imports():
    imports = set()
    for path in (ROOT / "src" / "episodic").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports.add(node.module.split(".")[0])
    return imports


def test_runtime_dependencies_declare_every_direct_import():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = {
        dep.split(">=")[0].strip().lower().replace("_", "-"): dep
        for dep in metadata["project"]["dependencies"]
    }

    assert set(IMPORT_TO_DIST.values()) <= set(declared)
    assert set(_direct_imports()) & set(IMPORT_TO_DIST) == set(IMPORT_TO_DIST)


def test_runtime_dependencies_cap_untested_major_versions():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = {
        dep.split(">=")[0].strip().lower().replace("_", "-"): dep
        for dep in metadata["project"]["dependencies"]
    }

    for dist in ("mcp", "pydantic", "starlette"):
        installed_major = int(version(dist).split(".")[0])
        assert f"<{installed_major + 1}" in declared[dist]
