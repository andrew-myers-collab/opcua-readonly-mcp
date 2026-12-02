"""Static read-only scan (RO2 and RO3) with the ast module.

Run: python -m opcua_readonly_mcp.selfscan [DIR]   (default: this package)
Exit 0 when clean, 1 on a hit. String literals and docstrings are not scanned.
"""

import ast
import os
import sys

GATEWAY = "uaread.py"
FORBIDDEN = frozenset({
    "write_value", "write_values", "write_attribute", "write_attributes",
    "set_value", "set_attribute", "set_writable",
    "call", "call_method",
    "create_subscription", "subscribe_data_change", "subscribe_events", "create_monitored_items",
    "add_nodes", "delete_nodes", "add_references", "delete_references",
    "add_variable", "add_object", "add_method", "add_folder", "register_nodes",
    "history_update", "history_read",
    "WriteValue", "WriteParameters", "CallMethodRequest", "CreateSubscriptionRequest",
    # Dynamic access and code loading.
    "getattr", "__getattribute__", "exec", "eval", "importlib", "__import__",
})
FORBIDDEN_IN_GATEWAY = frozenset({"write", "call"})


def _names(tree):
    """Yield (line, name) for every name, attribute, import, def, and argument."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute):
            yield node.lineno, node.attr
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if isinstance(node, ast.ImportFrom) and node.module:
                for part in node.module.split("."):
                    yield node.lineno, part
            for alias in node.names:
                for part in alias.name.split("."):
                    yield node.lineno, part
                if alias.asname:
                    yield node.lineno, alias.asname
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.lineno, node.name
        elif isinstance(node, ast.arg):
            yield node.lineno, node.arg
        elif isinstance(node, ast.keyword) and node.arg:
            yield node.lineno, node.arg


def _imports_asyncua(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] == "asyncua" for a in node.names):
                return node.lineno
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "asyncua":
            return node.lineno
    return None


def scan_file(path):
    """Return a list of 'file:line: problem' strings for one file."""
    with open(path, encoding="utf-8-sig") as f:
        tree = ast.parse(f.read(), filename=path)
    base = os.path.basename(path)
    banned = FORBIDDEN | (FORBIDDEN_IN_GATEWAY if base == GATEWAY else frozenset())
    hits = [f"{path}:{line}: forbidden name '{name}'" for line, name in _names(tree) if name in banned]
    line = _imports_asyncua(tree)
    if line is not None and base != GATEWAY:
        hits.append(f"{path}:{line}: asyncua import outside {GATEWAY}")
    return sorted(set(hits))


def scan(directory):
    """Scan every .py file under a directory. Return the hit list."""
    hits = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".py"):
                hits.extend(scan_file(os.path.join(root, name)))
    return hits


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    directory = argv[0] if argv else os.path.dirname(os.path.abspath(__file__))
    hits = scan(directory)
    for hit in hits:
        print(hit)
    print(f"selfscan: {len(hits)} hit(s) in {directory}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
