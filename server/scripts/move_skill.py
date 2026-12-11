#!/usr/bin/env python3
"""Move top-level definitions out of pipeline.py into a skills/ module.

Phase 2 tooling for splitting pipeline.py per skill. Lifts the named
definitions (with the comment block directly above each), writes them to
``antigua_core/skills/<module>.py`` with the imports they need, and rewires
pipeline.py: the definitions are removed, and every remaining reference to
a moved name points at the new module.

It refuses, and changes nothing, when a moved definition uses a name that
pipeline.py defines but that is not being moved; move it too, or put it in
a shared module first. The written module is a first draft: give it its
docstrings and types before committing (the lint ratchet holds new files to
zero findings).

    server/scripts/move_skill.py sports _handle_sports=handle
    server/scripts/move_skill.py lists _handle_list_add=handle_add _LIST_LABELS
"""

from __future__ import annotations

import argparse
import ast
import builtins
import re
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent / "antigua_core"
PIPELINE = CORE / "pipeline.py"


def top_level(tree: ast.Module) -> dict[str, ast.stmt]:
    """Map each name a top-level statement binds to that statement."""
    found: dict[str, ast.stmt] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        found[sub.id] = node
    return found


def imported_names(tree: ast.Module) -> dict[str, str]:
    """Map each name pipeline.py imports to an absolute import line for it."""
    lines: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                lines[bound] = f"import {alias.name}" + (
                    f" as {alias.asname}" if alias.asname else ""
                )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = "antigua_core" + ("." + module if module else "")
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.asname:
                    lines[bound] = f"from {module} import {alias.name} as {alias.asname}"
                else:
                    lines[bound] = f"from {module} import {alias.name}"
    return lines


def span(lines: list[str], node: ast.stmt) -> tuple[int, int]:
    """Line range (0-based, end exclusive) of a statement and its comment block."""
    start = node.lineno - 1
    decorators = getattr(node, "decorator_list", [])
    if decorators:
        start = decorators[0].lineno - 1
    while (
        start > 0
        and lines[start - 1].lstrip().startswith("#")
        and not lines[start - 1].startswith("# ──")
    ):
        start -= 1
    end = node.end_lineno or node.lineno
    return start, end


def used_names(node: ast.AST) -> set[str]:
    """Free names a statement reads: loaded at any depth, minus those it binds itself."""
    loads = {
        n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }
    bound = {
        n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }
    for sub in ast.walk(node):
        if isinstance(sub, ast.arg):
            bound.add(sub.arg)
        elif (isinstance(sub, ast.ExceptHandler) and sub.name) or (
            isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and sub is not node
        ):
            bound.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            bound |= {a.asname or a.name.split(".")[0] for a in sub.names}
    is_global = {g for sub in ast.walk(node) if isinstance(sub, ast.Global) for g in sub.names}
    return loads - (bound - is_global)


def plan(names: dict[str, str]) -> tuple[str, list[tuple[int, int]], list[str], bool] | str:
    """Check a move and work out what it takes.

    Args:
        names: Each pipeline.py name to move, mapped to its name in the module.

    Returns:
        (pipeline source, line spans to lift, import lines, uses log), or an
        error message when the move can't be made as asked.
    """
    source = PIPELINE.read_text()
    tree = ast.parse(source)
    defs = top_level(tree)
    imports = imported_names(tree)
    missing = [n for n in names if n not in defs]
    if missing:
        return f"not defined at top level in pipeline.py: {missing}"
    nodes = {id(defs[n]): defs[n] for n in names}
    needed: set[str] = set()
    for node in nodes.values():
        needed |= used_names(node)
    left_behind = sorted(n for n in needed if n in defs and n not in names and n != "log")
    if left_behind:
        return f"these pipeline.py names are used but not moved: {left_behind}"
    unknown = sorted(needed - set(names) - set(imports) - set(dir(builtins)) - {"log"})
    if unknown:
        return f"names with no import or definition: {unknown}"
    import_lines = sorted({imports[n] for n in needed if n in imports})
    lines = source.split("\n")
    spans = sorted(span(lines, node) for node in nodes.values())
    return source, spans, import_lines, "log" in needed


def rename(text: str, names: dict[str, str], prefix: str = "") -> str:
    """Point every reference to a moved name at its new name."""
    for old, new in names.items():
        text = re.sub(rf"(?<![\w.]){re.escape(old)}\b", prefix + new, text)
    return text


def module_text(target: Path, body: str, import_lines: list[str], *, uses_log: bool) -> str:
    """The new or extended skills/ module."""
    if target.exists():
        print("extending", target, "; add these imports if missing:", *import_lines, sep="\n  ")
        return target.read_text().rstrip("\n") + "\n\n\n" + body + "\n"
    if uses_log:
        import_lines = sorted([*import_lines, "import logging"])
    log_line = 'log = logging.getLogger("antigua_core")\n\n' if uses_log else ""
    return (
        f'"""TODO: what the {target.stem} skill does."""\n\n'
        "from __future__ import annotations\n\n"
        + "\n".join(import_lines)
        + "\n\n"
        + log_line
        + "\n"
        + body
        + "\n"
    )


def rewired_pipeline(
    lines: list[str], spans: list[tuple[int, int]], names: dict[str, str], module: str, alias: str
) -> str:
    """pipeline.py without the moved definitions, calling them in the module."""
    for start, end in reversed(spans):
        del lines[start:end]
    rest = re.sub(r"\n{4,}", "\n\n\n", rename("\n".join(lines), names, f"{alias}."))
    import_line = f"from .skills import {module} as {alias}\n"
    if import_line in rest:
        return rest
    anchor = (
        "from .skills import " if "from .skills import " in rest else "from . import spoken, turn\n"
    )
    if anchor.startswith("from .skills"):
        return rest.replace(anchor, import_line + anchor, 1)
    return rest.replace(anchor, anchor + import_line, 1)


def _absolute_import(match: re.Match[str]) -> str:
    """Rewrite a function-level ``from .x import`` for the module's new package."""
    module = f"antigua_core.{match.group(2)}" if match.group(2) else "antigua_core"
    return f"{match.group(1)}from {module} import"


def main() -> int:
    """Run the move; see the module docstring."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("module", help="the skills/ module to create or extend")
    parser.add_argument("names", nargs="+", help="NAME or NAME=new_name to move")
    parser.add_argument(
        "--alias", help="what pipeline.py calls the module (default <module>_handler)"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    names = dict(n.split("=", 1) if "=" in n else (n, n) for n in args.names)
    planned = plan(names)
    if isinstance(planned, str):
        sys.stderr.write(planned + "\n")
        return 1
    source, spans, import_lines, uses_log = planned
    lines = source.split("\n")
    body = rename("\n\n\n".join("\n".join(lines[a:b]).strip("\n") for a, b in spans), names)
    body = re.sub(r"^(\s+)from \.(\w*) import", _absolute_import, body, flags=re.MULTILINE)
    target = CORE / "skills" / f"{args.module}.py"
    text = module_text(target, body, import_lines, uses_log=uses_log)
    if args.dry_run:
        print(text)
        return 0
    target.write_text(text)
    PIPELINE.write_text(
        rewired_pipeline(lines, spans, names, args.module, args.alias or f"{args.module}_handler")
    )
    _rename_capabilities(names, args.module)
    print(f"moved {len(names)} definitions to {target.relative_to(CORE.parent.parent)}")
    return 0


def _rename_capabilities(names: dict[str, str], module: str) -> None:
    """Point capabilities.py's pre-handler names ("pipeline._handle_x") at the moved handlers."""
    caps = CORE / "capabilities.py"
    text = caps.read_text()
    for old, new in names.items():
        text = text.replace(f'"pipeline.{old}"', f'"{module}.{new}"')
    caps.write_text(text)


if __name__ == "__main__":
    sys.exit(main())
