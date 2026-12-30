#!/usr/bin/env python3
"""Run by test-build-package.sh: check_package_contents.py CHECKOUT EXTRACTED_PACKAGE.

1. Every local module that a shipped program imports, directly or not, is in the package.
2. Every file install.sh reads from the source tree is in the package.
"""
import ast
import re
import sys
from pathlib import Path

PROGRAMS = ("boat-chat/app.py", "boat-chat/telegram_bot.py", "boat-chat/telemetry_indexer.py",
            "control-panel/app.py", "agent-write/server.py", "agent-write/aw_admin.py",
            "agent-mcp/server.py", "agent-mcp/mcp_admin.py",
            "scripts/vesselstack-alerts.py", "scripts/deploy-chat.py", "scripts/provision-ha-integrations.py",
            "displays/displayctl.py", "ha-setup/hasetup.py", "wizard/app.py", "vesselstack-wizard.py")
MODULE_DIRS = ("common", "boat-chat", "control-panel", "agent-write", "agent-mcp", "displays", "ha-setup")
# Not part of a release: the owner's own settings and the offline bundle prepared beside it.
NOT_PACKAGED = ("vesselstack.env", "offline/")


def imported(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                yield node.module
                yield from (node.module + "." + alias.name for alias in node.names)
            elif node.level:
                yield from (alias.name for alias in node.names)


def local_files(root, start, name):
    """The files of this checkout that `import name` in `start` can mean."""
    parts = name.split(".")
    for base in [start.parent] + [root / item for item in MODULE_DIRS]:
        for length in range(len(parts), 0, -1):
            stem = base.joinpath(*parts[:length])
            for found in (stem.with_suffix(".py"), stem / "__init__.py"):
                if found.is_file():
                    return [found]
    return []


def main(root, package):
    missing = []
    todo = [root / item for item in PROGRAMS if (root / item).is_file()]
    seen = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        if not (package / path.relative_to(root)).is_file():
            missing.append("imported but not packaged: %s" % path.relative_to(root))
        for name in imported(path):
            todo.extend(local_files(root, path, name))

    install = (package / "install.sh").read_text(encoding="utf-8")
    sources = set(re.findall(r'\$\{?(?:SOURCE_ROOT|SCRIPT_DIR)\}?/([A-Za-z0-9_./-]+)', install))
    for tree in re.findall(r'tar -C "\$SOURCE_ROOT/([A-Za-z0-9_-]+)"', install):
        sources.add(tree)
    archived = re.search(r'-cf - (install\.sh VERSION [^\\\n|]+)', install)
    if archived is None:
        missing.append("the list of files install.sh keeps for itself was not found")
    else:
        sources.update(archived.group(1).split())
    for name in sorted(sources):
        name = name.rstrip("./")
        if name and not name.startswith(NOT_PACKAGED) and not (package / name).exists():
            missing.append("read by install.sh but not packaged: %s" % name)
    for pattern in re.findall(r'"\$SOURCE_ROOT"/([A-Za-z0-9_-]+/\*\.py)', install):
        if not any(package.glob(pattern)):
            missing.append("install.sh copies %s and the package has none" % pattern)

    print("package contents: %d modules, %d install sources" % (len(seen), len(sources)))
    for line in missing:
        print(line, file=sys.stderr)
    return 1 if missing or len(seen) < 30 or "agent-write/*.py" not in install or "agent-mcp/*.py" not in install else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
