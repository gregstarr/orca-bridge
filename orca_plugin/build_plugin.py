"""Build, verify, and optionally install the self-contained OrcaSlicer 2.5+ plugin.

OrcaSlicer discovers locally side-loaded plugins as a single .py (or .whl) inside:
  <OrcaSlicer data_dir>/orca_plugins/<plugin_dir>/

This script bundles threemf_compiler.py, onshape_client.py, AST-extracted URL/ID
helpers from send_to_orca.py, and onshape_bridge_plugin.py into one zero-dependency
pure-stdlib .py file so it runs cleanly inside OrcaSlicer's embedded CPython.

Usage:
  python3 orca_plugin/build_plugin.py
  python3 orca_plugin/build_plugin.py --check
  python3 orca_plugin/build_plugin.py --install
  python3 orca_plugin/build_plugin.py --install --datadir "/path/to/OrcaSlicer"
"""

from __future__ import annotations

import argparse
import ast
import os
from pathlib import Path
import re
import shutil
import sys

PLUGIN_DIR = Path(__file__).resolve().parent
REPO_ROOT = PLUGIN_DIR.parent
BRIDGE_DIR = REPO_ROOT / "orca_bridge"
DEFAULT_DIST_FILE = PLUGIN_DIR / "dist" / "onshape_bridge" / "onshape_bridge.py"

FUTURE_IMPORT_RE = re.compile(r"^from __future__ import [^\n]+\n?", re.MULTILINE)
PEP723_BLOCK_RE = re.compile(r"^# /// script\r?\n(?:#[^\n]*\r?\n)*?# ///\r?\n*", re.MULTILINE)
PLUGIN_METADATA_HEADER = (
    "# /// script\n"
    '# requires-python = ">=3.11"\n'
    "# dependencies = []\n"
    "#\n"
    "# [tool.orcaslicer.plugin]\n"
    '# id = "onshape_bridge"\n'
    '# name = "Onshape Bridge"\n'
    '# version = "1.1.0"\n'
    '# author = "OrcaBridge"\n'
    '# description = "Pull Onshape Part Studios directly into OrcaSlicer via 1-call glTF bulk export with Multi-Plate layouts, Face Print Pauses, Composite Part assemblies, OrcaPartConfig overrides, active preset preservation, and microversion caching."\n'
    "# ///\n\n"
)
ALLOWED_TOP_LEVEL_MODULES = frozenset(getattr(sys, "stdlib_module_names", set())) | {
    "orca",
    "__future__",
}
INTRA_BUNDLE_MODULES = frozenset({"threemf_compiler", "onshape_client", "send_to_orca"})
URL_PARSER_SEED_NAMES = frozenset(
    {
        "ONSHAPE_URL_RE",
        "ONSHAPE_ID_RE",
        "_ONSHAPE_ID_RE",
        "parse_onshape_url",
        "validate_onshape_id",
        "_validate_onshape_id",
        "validate_onshape_ids",
    }
)


def _strip_future_imports(source: str) -> str:
    cleaned = PEP723_BLOCK_RE.sub("", source)
    return FUTURE_IMPORT_RE.sub("", cleaned)


def _node_defined_names(node: ast.stmt) -> set[str]:
    """Return top-level symbol names bound by an AST statement."""
    names: set[str] = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        names.add(node.name)
    elif isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    if isinstance(elt, ast.Name):
                        names.add(elt.id)
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        names.add(node.target.id)
    return names


def _referenced_names(node: ast.AST) -> set[str]:
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


def _slice_source_lines(lines: list[str], node: ast.stmt) -> str:
    start = node.lineno
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.decorator_list:
        start = min(start, *(d.lineno for d in node.decorator_list))
    end = node.end_lineno or node.lineno
    return "".join(lines[start - 1 : end]).rstrip()


def _extract_parse_onshape_url(
    send_to_orca_src: str,
    *,
    already_defined: set[str] | None = None,
) -> str:
    """Extract ONSHAPE_URL_RE, parse_onshape_url, and ID helpers from send_to_orca.py via AST."""
    tree = ast.parse(send_to_orca_src, filename="send_to_orca.py")
    lines = send_to_orca_src.splitlines(keepends=True)
    existing = set(already_defined or ())

    # Map top-level symbol name -> index in tree.body (ignoring imports)
    defs_by_name: dict[str, int] = {}
    import_nodes: list[ast.stmt] = []
    for idx, node in enumerate(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            import_nodes.append(node)
            continue
        for name in _node_defined_names(node):
            defs_by_name[name] = idx

    if "parse_onshape_url" not in defs_by_name:
        raise RuntimeError("send_to_orca.py is missing top-level function 'parse_onshape_url'")
    if "ONSHAPE_URL_RE" not in defs_by_name:
        raise RuntimeError("send_to_orca.py is missing top-level pattern 'ONSHAPE_URL_RE'")

    selected_indices: set[int] = set()
    queue: list[str] = [
        name for name in URL_PARSER_SEED_NAMES if name in defs_by_name and name not in existing
    ]
    # Always include core URL parser symbols
    for required in ("ONSHAPE_URL_RE", "parse_onshape_url"):
        if required not in queue:
            queue.append(required)

    visited: set[str] = set()
    while queue:
        sym = queue.pop(0)
        if sym in visited or sym not in defs_by_name:
            continue
        visited.add(sym)
        idx = defs_by_name[sym]
        selected_indices.add(idx)
        for ref in _referenced_names(tree.body[idx]):
            if ref in defs_by_name and ref not in visited and ref not in existing:
                queue.append(ref)

    selected_nodes = [tree.body[i] for i in sorted(selected_indices)]
    needed_refs: set[str] = set()
    for node in selected_nodes:
        needed_refs |= _referenced_names(node)

    # Pull only stdlib imports from send_to_orca.py that are referenced by the extracted nodes
    extracted_imports: list[str] = []
    for imp in import_nodes:
        if isinstance(imp, ast.ImportFrom):
            mod_root = (imp.module or "").split(".")[0]
            if mod_root == "__future__" or mod_root in INTRA_BUNDLE_MODULES:
                continue
            if mod_root not in ALLOWED_TOP_LEVEL_MODULES:
                continue
            kept_aliases = [
                alias for alias in imp.names if (alias.asname or alias.name) in needed_refs
            ]
            if kept_aliases:
                names_str = ", ".join(
                    f"{a.name} as {a.asname}" if a.asname else a.name for a in kept_aliases
                )
                extracted_imports.append(f"from {imp.module} import {names_str}")
        elif isinstance(imp, ast.Import):
            kept_aliases = [
                alias
                for alias in imp.names
                if (alias.asname or alias.name.split(".")[0]) in needed_refs
                and alias.name.split(".")[0] in ALLOWED_TOP_LEVEL_MODULES
            ]
            if kept_aliases:
                names_str = ", ".join(
                    f"{a.name} as {a.asname}" if a.asname else a.name for a in kept_aliases
                )
                extracted_imports.append(f"import {names_str}")

    if not any("urllib.parse" in line for line in extracted_imports):
        extracted_imports.append("from urllib.parse import parse_qs, urlparse")

    parts: list[str] = ["\n".join(extracted_imports)]
    for node in selected_nodes:
        parts.append(_slice_source_lines(lines, node))
    return "\n\n".join(parts) + "\n"


def _strip_intra_bundle_top_level_imports(source: str, filename: str) -> str:
    """Remove top-level imports of sibling modules already concatenated earlier in the bundle."""
    tree = ast.parse(source, filename=filename)
    remove_lines: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in INTRA_BUNDLE_MODULES:
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                remove_lines.add(ln)
        elif isinstance(node, ast.Import) and all(
            a.name.split(".")[0] in INTRA_BUNDLE_MODULES for a in node.names
        ):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                remove_lines.add(ln)
    if not remove_lines:
        return source
    kept = [
        line for idx, line in enumerate(source.splitlines(keepends=True), start=1) if idx not in remove_lines
    ]
    return "".join(kept)


def _top_level_defs(source: str, filename: str) -> set[str]:
    tree = ast.parse(source, filename=filename)
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def validate_bundle_ast(
    bundle: str,
    *,
    filename: str = "onshape_bridge.py",
    section_defs: list[tuple[str, set[str]]] | None = None,
) -> None:
    """Validate bundled source via AST: syntax, stdlib+orca-only top-level imports, and unique defs."""
    tree = ast.parse(bundle, filename=filename)

    # 1. Verify zero third-party top-level imports (guarded try/except or if-blocks are allowed)
    disallowed_imports: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_TOP_LEVEL_MODULES:
                    disallowed_imports.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                disallowed_imports.append(f"line {node.lineno}: relative import")
                continue
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_TOP_LEVEL_MODULES:
                disallowed_imports.append(f"line {node.lineno}: from {node.module} import ...")

    if disallowed_imports:
        raise ValueError(
            "Bundle contains non-stdlib top-level import(s) incompatible with OrcaSlicer's embedded Python:\n  - "
            + "\n  - ".join(disallowed_imports)
        )

    # 2. Verify no duplicate top-level function/class definitions across concatenated modules
    seen_defs: dict[str, int] = {}
    duplicates: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name in seen_defs:
                duplicates.append(
                    f"'{node.name}' defined at line {seen_defs[node.name]} and again at line {node.lineno}"
                )
            else:
                seen_defs[node.name] = node.lineno

    if section_defs:
        owner_by_name: dict[str, str] = {}
        for sec_name, names in section_defs:
            for name in sorted(names):
                if name in owner_by_name:
                    msg = f"'{name}' defined in both {owner_by_name[name]} and {sec_name}"
                    if not any(f"'{name}'" in d for d in duplicates):
                        duplicates.append(msg)
                else:
                    owner_by_name[name] = sec_name

    if duplicates:
        raise ValueError(
            "Bundle contains duplicate top-level function/class definition(s):\n  - "
            + "\n  - ".join(duplicates)
        )

    # 3. Compile bytecode check
    compile(tree, filename, "exec")


def render_single_file_plugin(output_name: str = str(DEFAULT_DIST_FILE)) -> str:
    """Render and AST-validate the self-contained single-file OrcaSlicer plugin source."""
    threemf_src = _strip_future_imports((BRIDGE_DIR / "threemf_compiler.py").read_text(encoding="utf-8"))
    threemf_defs = _top_level_defs(threemf_src, "threemf_compiler.py")

    onshape_raw = _strip_future_imports((BRIDGE_DIR / "onshape_client.py").read_text(encoding="utf-8"))
    onshape_src = _strip_intra_bundle_top_level_imports(onshape_raw, "onshape_client.py")
    onshape_defs = _top_level_defs(onshape_src, "onshape_client.py")

    url_parser_src = _extract_parse_onshape_url(
        (BRIDGE_DIR / "send_to_orca.py").read_text(encoding="utf-8"),
        already_defined=threemf_defs | onshape_defs,
    )
    url_parser_defs = _top_level_defs(url_parser_src, "send_to_orca.py")

    plugin_src = _strip_future_imports((PLUGIN_DIR / "onshape_bridge_plugin.py").read_text(encoding="utf-8"))
    plugin_defs = _top_level_defs(plugin_src, "onshape_bridge_plugin.py")

    banner = (
        PLUGIN_METADATA_HEADER
        + '"""OrcaSlicer 2.5+ Self-Contained Plugin: Onshape Bridge.\n'
        "\n"
        "AUTO-GENERATED by orca_plugin/build_plugin.py from:\n"
        "  - orca_bridge/threemf_compiler.py\n"
        "  - orca_bridge/onshape_client.py\n"
        "  - orca_bridge/send_to_orca.py (parse_onshape_url)\n"
        "  - orca_plugin/onshape_bridge_plugin.py\n"
        '"""\n\n'
        "from __future__ import annotations\n\n"
        "import sys as _orca_bundle_sys\n"
        "import types as _orca_bundle_types\n"
        "_orca_bundle_created_mod = __name__ not in _orca_bundle_sys.modules\n"
        "if _orca_bundle_created_mod:\n"
        "    _orca_bundle_mod = _orca_bundle_types.ModuleType(__name__)\n"
        "    _orca_bundle_mod.__file__ = globals().get('__file__', '')\n"
        "    _orca_bundle_sys.modules[__name__] = _orca_bundle_mod\n\n"
    )

    footer = (
        "\n\nif _orca_bundle_created_mod:\n"
        "    _orca_bundle_sys.modules[__name__].__dict__.update(globals())\n"
    )

    sections = [
        banner,
        "# ============================================================================\n",
        "# 1. Multi-part Orca .3mf compiler (orca_bridge/threemf_compiler.py)\n",
        "# ============================================================================\n",
        threemf_src.rstrip(),
        "\n\n# ============================================================================\n",
        "# 2. Onshape REST client (orca_bridge/onshape_client.py)\n",
        "# ============================================================================\n",
        onshape_src.rstrip(),
        "\n\n# ============================================================================\n",
        "# 3. Onshape Part Studio URL parser (orca_bridge/send_to_orca.py)\n",
        "# ============================================================================\n",
        url_parser_src.rstrip(),
        "\n\n# ============================================================================\n",
        "# 4. OrcaSlicer 2.5+ Plugin UI & Capability (orca_plugin/onshape_bridge_plugin.py)\n",
        "# ============================================================================\n",
        plugin_src.rstrip(),
        footer,
    ]

    bundle = "".join(sections).replace("\r\n", "\n")
    validate_bundle_ast(
        bundle,
        filename=output_name,
        section_defs=[
            ("threemf_compiler.py", threemf_defs),
            ("onshape_client.py", onshape_defs),
            ("send_to_orca.py", url_parser_defs),
            ("onshape_bridge_plugin.py", plugin_defs),
        ],
    )
    return bundle


def build_single_file_plugin(output_path: Path = DEFAULT_DIST_FILE) -> Path:
    """Generate the self-contained single-file OrcaSlicer plugin."""
    bundle = render_single_file_plugin(str(output_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(bundle)
    return output_path


def check_bundle_up_to_date(output_path: Path = DEFAULT_DIST_FILE) -> tuple[bool, str]:
    """Compare on-disk bundle against freshly rendered output."""
    expected = render_single_file_plugin(str(output_path))
    if not output_path.is_file():
        return False, f"Bundle missing: {output_path}. Run `python3 orca_plugin/build_plugin.py`."
    current = output_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if current != expected:
        return (
            False,
            f"Bundle is stale: {output_path} differs from current sources. "
            "Run `python3 orca_plugin/build_plugin.py` to rebuild.",
        )
    return True, f"Bundle is up to date: {output_path} ({len(expected.encode('utf-8')):,} bytes)"


def detect_orca_datadir(explicit: Path | None = None) -> Path | None:
    """Locate OrcaSlicer's user data directory across Windows, macOS, and Linux."""
    if explicit is not None:
        return explicit.expanduser().resolve()

    home = Path.home()
    candidates: list[Path] = []

    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "OrcaSlicer")
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            candidates.append(Path(local_appdata) / "OrcaSlicer")
    elif sys.platform == "darwin":
        candidates.append(home / "Library" / "Application Support" / "OrcaSlicer")
    else:
        xdg_config = os.environ.get("XDG_CONFIG_HOME")
        if xdg_config:
            candidates.append(Path(xdg_config) / "OrcaSlicer")
        candidates.append(home / ".config" / "OrcaSlicer")
        # Flatpak
        candidates.append(
            home / ".var" / "app" / "io.github.softfever.OrcaSlicer" / "config" / "OrcaSlicer"
        )
        # Snap
        candidates.append(home / "snap" / "orca-slicer" / "current" / ".config" / "OrcaSlicer")
        candidates.append(home / "snap" / "orcaslicer" / "current" / ".config" / "OrcaSlicer")

    for cand in candidates:
        if cand.is_dir():
            return cand.resolve()
    return None


def install_plugin(bundle_path: Path, datadir: Path) -> Path:
    dest_dir = datadir / "orca_plugins" / "onshape_bridge"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "onshape_bridge.py"
    shutil.copy2(bundle_path, dest_file)
    return dest_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and install the OrcaSlicer Onshape Bridge plugin.")
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_DIST_FILE,
        help="Output path for the single-file plugin bundle",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the built bundle matches current sources without writing (exits non-zero if stale)",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Copy the built plugin into OrcaSlicer's orca_plugins/onshape_bridge/ directory",
    )
    parser.add_argument(
        "--datadir",
        type=Path,
        default=None,
        help="Explicit OrcaSlicer data directory (auto-detected if omitted)",
    )
    args = parser.parse_args(argv)

    if args.check:
        ok, msg = check_bundle_up_to_date(args.out)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    bundle = build_single_file_plugin(args.out)
    print(f"Built single-file OrcaSlicer plugin -> {bundle} ({bundle.stat().st_size:,} bytes)")

    if args.install:
        datadir = detect_orca_datadir(args.datadir)
        if datadir is None:
            print(
                "Could not auto-detect OrcaSlicer data directory. Pass --datadir /path/to/OrcaSlicer "
                "or copy the built .py file manually into <OrcaSlicer data_dir>/orca_plugins/onshape_bridge/.",
                file=sys.stderr,
            )
            return 1
        installed = install_plugin(bundle, datadir)
        print(f"Installed plugin -> {installed}")
        print("Restart OrcaSlicer (v2.5+) and enable it under File > Plugins.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
