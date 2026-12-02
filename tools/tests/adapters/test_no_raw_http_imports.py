"""AST audit banning raw HTTP client imports across tools/ and curl/wget in prod packages."""

import ast
from pathlib import Path

TOOLS_ROOT = Path(__file__).resolve().parents[2]
PROD_ROOTS = (TOOLS_ROOT / "buildfarm_tools", TOOLS_ROOT / "testfarm_stage")
FORBIDDEN_PREFIXES = ("requests", "urllib.request", "urllib3", "httpx", "aiohttp", "http.client")
FORBIDDEN_SUBMODULES = {("urllib", "request"), ("http", "client")}
FORBIDDEN_BINARIES = frozenset({"curl", "wget"})


def _is_forbidden_module(name: str) -> bool:
    return any(name == prefix or name.startswith(f"{prefix}.") for prefix in FORBIDDEN_PREFIXES)


def scan_python_ast(source: str, *, check_subprocess_bins: bool) -> list[str]:
    violations: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_module(alias.name):
                    violations.append(f"L{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _is_forbidden_module(mod):
                violations.append(f"L{node.lineno}: from {mod} import ...")
            for alias in node.names:
                if (mod, alias.name) in FORBIDDEN_SUBMODULES:
                    violations.append(f"L{node.lineno}: from {mod} import {alias.name}")
        elif isinstance(node, ast.Call):
            fn = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            arg0 = (
                node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
            )
            if (
                fn in {"__import__", "import_module"}
                and isinstance(arg0, str)
                and _is_forbidden_module(arg0)
            ):
                violations.append(f"L{node.lineno}: {fn}({arg0!r})")
            for sub in ast.walk(node) if check_subprocess_bins else ():
                val = (
                    sub.value
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                    else ""
                )
                if hit := ({tok.rsplit("/", 1)[-1] for tok in val.split()} & FORBIDDEN_BINARIES):
                    violations.append(f"L{node.lineno}: subprocess binary {sorted(hit)}")
    return violations


def test_zero_raw_http_imports_or_curl_subprocesses_across_tools() -> None:
    py_files = sorted(TOOLS_ROOT.rglob("*.py"))
    assert py_files
    assert any((TOOLS_ROOT / "testfarm_stage/cli.py").is_relative_to(r) for r in PROD_ROOTS)
    found = {
        str(p.relative_to(TOOLS_ROOT)): hits
        for p in py_files
        if (
            hits := scan_python_ast(
                p.read_text("utf-8"),
                check_subprocess_bins=any(p.is_relative_to(r) for r in PROD_ROOTS),
            )
        )
    }
    assert found == {}
    ok = "from urllib.parse import urlparse\nimport jenkinsapi\n"
    assert scan_python_ast(ok, check_subprocess_bins=True) == []
    bad_snippets = (
        "import requests",
        "from urllib import request",
        "from http import client",
        "import httpx",
        'subprocess.run(["curl", "-fsSL", "http://jenkins:8080"])',
        'subprocess.Popen(["/usr/bin/wget", "http://jenkins:8080"])',
    )
    assert all(scan_python_ast(s, check_subprocess_bins=True) for s in bad_snippets)
