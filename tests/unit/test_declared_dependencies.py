import ast
import pathlib
import sys
import tomllib
from importlib.metadata import version

from packaging.requirements import Requirement

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _declared_dependencies():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return {
        req.name.lower().replace("_", "-"): req.specifier
        for req in map(Requirement, metadata["project"]["dependencies"])
    }


def _direct_third_party_imports():
    imports = set()
    for path in (ROOT / "src" / "episodic").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imports.add(node.module.split(".")[0])
    return {name for name in imports - set(sys.stdlib_module_names) if name != "episodic"}


def test_runtime_dependencies_declare_every_direct_import():
    declared = _declared_dependencies()
    unknown = {
        name
        for name in _direct_third_party_imports()
        if name.lower().replace("_", "-") not in declared
    }

    assert not unknown


def test_runtime_dependencies_cap_untested_major_versions():
    declared = _declared_dependencies()

    for dist in ("mcp", "pydantic", "starlette"):
        installed_major = int(version(dist).split(".")[0])
        assert f"<{installed_major + 1}" in {str(spec) for spec in declared[dist]}
