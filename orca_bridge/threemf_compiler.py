"""Pure-Python binary STL reader & multi-part Orca Slicer .3mf OPC compiler.

Zero native/C-extension dependencies: parses binary (and ASCII fallback) millimeter STLs
directly using Python's standard library, deduplicates shared vertices, shifts the entire
assembly uniformly onto Z = 0 centered on the configured build plate, and writes a valid
Orca-native multi-part .3mf archive with Metadata/model_settings.config.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
import struct
from typing import Any
from xml.sax.saxutils import escape
import zipfile


ORDERED_ORCA_KEYS = (
    "wall_loops",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "top_shell_layers",
    "bottom_shell_layers",
    "fuzzy_skin",
    "extruder",
    "enable_support",
    "support_type",
    "support_style",
    "counterbore_hole_bridging",
)
# OrcaSlicer PrintObjectConfig keys: honored on <object> in Metadata/model_settings.config
# (ignored when placed only on <part> inside a multi-part assembly).
OBJECT_LEVEL_ORCA_KEYS = frozenset(
    {
        "enable_support",
        "support_type",
        "support_style",
        "counterbore_hole_bridging",
        "bridge_no_support",
        "independent_support_layer_height",
        "xy_hole_compensation",
        "xy_contour_compensation",
        "elefant_foot_compensation",
        "elefant_foot_compensation_layers",
        "slice_closing_radius",
        "slicing_mode",
        "spiral_mode",
        "flush_into_objects",
        "flush_into_infill",
        "flush_into_support",
        "print_order",
        "wall_sequence",
        "precise_outer_wall",
        "precise_z_height",
    }
)
OBJECT_LEVEL_ORCA_PREFIXES = (
    "support_",
    "tree_support_",
    "raft_",
    "brim_",
    "make_overhang_printable",
)
RESERVED_CONFIG_KEYS = frozenset({"subtype", "name", "matrix", "extra_overrides", "orca_support_role"})
VALID_ORCA_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def is_object_level_orca_key(key: str) -> bool:
    """Return True if an OrcaSlicer setting belongs on <object> (PrintObjectConfig)."""
    return key in OBJECT_LEVEL_ORCA_KEYS or any(
        key.startswith(prefix) for prefix in OBJECT_LEVEL_ORCA_PREFIXES
    )


Vertex = tuple[float, float, float]
Triangle = tuple[int, int, int]


@dataclass
class MeshPartInput:
    name: str
    vertices: list[Vertex]
    faces: list[Triangle]
    orca_config: dict[str, Any]


def read_stl_mesh(stl_path: Path) -> tuple[list[Vertex], list[Triangle]]:
    """Load a binary or ASCII STL file into indexed (vertices, faces) lists."""
    data = stl_path.read_bytes()
    if len(data) < 84:
        raise ValueError(f"STL file too small ({len(data)} bytes): {stl_path}")

    tri_count = struct.unpack_from("<I", data, 80)[0]
    expected_binary_len = 84 + tri_count * 50

    if expected_binary_len == len(data):
        return _parse_binary_stl(data, tri_count)

    # ASCII fallback if file starts with "solid"
    if data[:5].lower() == b"solid":
        return _parse_ascii_stl(data.decode("utf-8", errors="replace"))

    raise ValueError(
        f"Unrecognized STL layout for {stl_path.name}: size={len(data)}, expected={expected_binary_len}"
    )


def _parse_binary_stl(data: bytes, tri_count: int) -> tuple[list[Vertex], list[Triangle]]:
    vert_index: dict[tuple[int, int, int], int] = {}
    vertices: list[Vertex] = []
    faces: list[Triangle] = []

    offset = 84
    unpack = struct.Struct("<12fH").unpack_from

    for _ in range(tri_count):
        vals = unpack(data, offset)
        offset += 50
        # vals[0:3] is normal; vals[3:12] are v1, v2, v3
        tri: list[int] = []
        for base in (3, 6, 9):
            x, y, z = vals[base], vals[base + 1], vals[base + 2]
            key = (round(x * 10000), round(y * 10000), round(z * 10000))
            idx = vert_index.get(key)
            if idx is None:
                idx = len(vertices)
                vert_index[key] = idx
                vertices.append((float(x), float(y), float(z)))
            tri.append(idx)
        if tri[0] != tri[1] and tri[1] != tri[2] and tri[2] != tri[0]:
            faces.append((tri[0], tri[1], tri[2]))

    return vertices, faces


def _parse_ascii_stl(text: str) -> tuple[list[Vertex], list[Triangle]]:
    vert_index: dict[tuple[int, int, int], int] = {}
    vertices: list[Vertex] = []
    faces: list[Triangle] = []
    cur: list[int] = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("vertex "):
            parts = stripped.split()
            if len(parts) >= 4:
                x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                key = (round(x * 10000), round(y * 10000), round(z * 10000))
                idx = vert_index.get(key)
                if idx is None:
                    idx = len(vertices)
                    vert_index[key] = idx
                    vertices.append((x, y, z))
                cur.append(idx)
                if len(cur) == 3:
                    if cur[0] != cur[1] and cur[1] != cur[2] and cur[2] != cur[0]:
                        faces.append((cur[0], cur[1], cur[2]))
                    cur = []
    return vertices, faces


def write_binary_stl(dest_path: Path, vertices: list[Vertex], faces: list[Triangle]) -> Path:
    """Write an indexed mesh out as a standard binary STL (useful for tests & probes)."""
    header = b"OrcaBridge Binary STL".ljust(80, b" ")
    chunks = [header, struct.pack("<I", len(faces))]
    pack = struct.Struct("<12fH").pack

    for v1_i, v2_i, v3_i in faces:
        a = vertices[v1_i]
        b = vertices[v2_i]
        c = vertices[v3_i]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        chunks.append(
            pack(
                nx / mag,
                ny / mag,
                nz / mag,
                a[0],
                a[1],
                a[2],
                b[0],
                b[1],
                b[2],
                c[0],
                c[1],
                c[2],
                0,
            )
        )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(b"".join(chunks))
    return dest_path


def load_stl_part(name: str, stl_path: Path, orca_config: dict[str, Any]) -> MeshPartInput:
    vertices, faces = read_stl_mesh(stl_path)
    return MeshPartInput(
        name=name,
        vertices=vertices,
        faces=faces,
        orca_config=dict(orca_config or {}),
    )


def _xml_attr(value: str) -> str:
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _deterministic_uuid(index: int) -> str:
    return f"{index:08x}-61cb-4c03-9d28-80fed5dfa1dc"


def parse_extra_overrides(raw: str) -> dict[str, str]:
    """Parse comma/semicolon/newline-separated 'key=value' overrides into a dict."""
    parsed: dict[str, str] = {}
    if not raw or not raw.strip():
        return parsed

    for token in re.split(r"[,;\r\n]+", raw):
        item = token.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(
                f"Invalid Extra Override '{item}': expected 'key=value' (e.g. ironing_type=top)."
            )
        key, val = item.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or not VALID_ORCA_KEY_RE.match(key):
            raise ValueError(
                f"Invalid Orca setting key '{key}' in Extra Overrides (use letters, digits, '_', '-', '.', ':')."
            )
        if not val:
            raise ValueError(f"Empty value for Orca setting '{key}' in Extra Overrides.")
        parsed[key] = val
    return parsed


def _collect_object_level_overrides(
    normalized_parts: list[tuple[str, str, dict[str, Any]]],
) -> dict[str, str]:
    """Promote OrcaSlicer object-level settings onto the parent <object>.

    Precedence:
      1. Primary normal_part bodies (no internal orca_support_role).
         If multiple primary parts disagree on enable_support, "1" wins.
      2. Non-primary parts (e.g. support_enforcer / modifier_part) for keys
         not already set by primary parts, never allowing non-normal parts to
         force enable_support="0" on the parent assembly.
      3. Smart-support auxiliary normal_part bodies (orca_support_role set)
         only as a fallback when no higher-priority part set the key.
    """
    primary_overrides: dict[str, str] = {}
    secondary_overrides: dict[str, str] = {}
    auxiliary_overrides: dict[str, str] = {}

    for subtype, support_role, cfg in normalized_parts:
        is_primary_normal = subtype == "normal_part" and not support_role
        is_aux_normal = subtype == "normal_part" and bool(support_role)

        for key, raw_val in cfg.items():
            if key in RESERVED_CONFIG_KEYS or raw_val is None or not is_object_level_orca_key(key):
                continue
            val = str(raw_val)
            if is_primary_normal:
                if key == "enable_support" and primary_overrides.get("enable_support") == "1":
                    continue
                primary_overrides[key] = val
            elif is_aux_normal:
                if key == "enable_support" and auxiliary_overrides.get("enable_support") == "1":
                    continue
                auxiliary_overrides[key] = val
            else:
                # Never allow blockers/enforcers/modifiers/negatives to disable object supports
                if key == "enable_support" and val == "0":
                    continue
                secondary_overrides[key] = val

    merged: dict[str, str] = {}
    merged.update(auxiliary_overrides)
    merged.update(secondary_overrides)
    merged.update(primary_overrides)
    return merged


def build_model_settings_xml(
    parts: list[MeshPartInput],
    assembly_name: str = "Print_Prep",
    plate_center: tuple[float, float] = (125.0, 125.0),
) -> str:
    assembly_obj_id = len(parts) + 1
    part_blocks: list[str] = []
    normalized_parts: list[tuple[str, str, dict[str, Any]]] = []

    for idx, part in enumerate(parts, start=1):
        merged_cfg: dict[str, Any] = dict(part.orca_config or {})
        raw_extra = merged_cfg.pop("extra_overrides", None)
        if isinstance(raw_extra, str) and raw_extra.strip():
            merged_cfg.update(parse_extra_overrides(raw_extra))

        subtype = str(merged_cfg.get("subtype") or "normal_part")
        support_role = str(merged_cfg.get("orca_support_role") or "")
        normalized_parts.append((subtype, support_role, merged_cfg))

        meta_lines = [
            f'      <metadata key="name" value="{_xml_attr(part.name)}"/>',
            '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>',
        ]
        # OrcaSlicer 2.5.3 writes extruder="0" (inherit) on modifier/blocker parts unless explicitly set
        if subtype != "normal_part" and "extruder" not in merged_cfg:
            meta_lines.append('      <metadata key="extruder" value="0"/>')

        emitted: set[str] = set()
        for key in ORDERED_ORCA_KEYS:
            if key in merged_cfg and merged_cfg[key] is not None:
                val = str(merged_cfg[key])
                meta_lines.append(f'      <metadata key="{key}" value="{_xml_attr(val)}"/>')
                emitted.add(key)

        for key in sorted(merged_cfg.keys()):
            if key in emitted or key in RESERVED_CONFIG_KEYS or merged_cfg[key] is None:
                continue
            if not VALID_ORCA_KEY_RE.match(key):
                raise ValueError(f"Invalid Orca metadata key '{key}' on part '{part.name}'.")
            val = str(merged_cfg[key])
            meta_lines.append(f'      <metadata key="{key}" value="{_xml_attr(val)}"/>')

        meta_lines.append(
            '      <mesh_stat edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>'
        )

        part_blocks.append(
            f'    <part id="{idx}" subtype="{_xml_attr(subtype)}">\n'
            + "\n".join(meta_lines)
            + "\n    </part>"
        )

    object_overrides = _collect_object_level_overrides(normalized_parts)
    object_meta_lines = [
        f'    <metadata key="name" value="{_xml_attr(assembly_name)}"/>',
        '    <metadata key="extruder" value="1"/>',
    ]
    emitted_obj_keys: set[str] = set()
    for key in ORDERED_ORCA_KEYS:
        if key in object_overrides:
            object_meta_lines.append(
                f'    <metadata key="{key}" value="{_xml_attr(object_overrides[key])}"/>'
            )
            emitted_obj_keys.add(key)
    for key in sorted(object_overrides.keys()):
        if key in emitted_obj_keys:
            continue
        object_meta_lines.append(
            f'    <metadata key="{key}" value="{_xml_attr(object_overrides[key])}"/>'
        )

    cx, cy = plate_center
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<config>",
            f'  <object id="{assembly_obj_id}" auto_drop="1">',
            *object_meta_lines,
            *part_blocks,
            "  </object>",
            "  <plate>",
            '    <metadata key="plater_id" value="1"/>',
            f'    <metadata key="plater_name" value="{_xml_attr(assembly_name)}"/>',
            '    <metadata key="locked" value="false"/>',
            '    <metadata key="filament_map_mode" value="Auto For Flush"/>',
            '    <metadata key="filament_maps" value="1"/>',
            '    <metadata key="filament_volume_maps" value="0"/>',
            "    <model_instance>",
            f'      <metadata key="object_id" value="{assembly_obj_id}"/>',
            '      <metadata key="instance_id" value="0"/>',
            '      <metadata key="identify_id" value="101"/>',
            "    </model_instance>",
            "  </plate>",
            "  <assemble>",
            f'    <assemble_item object_id="{assembly_obj_id}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 {cx:.2f} {cy:.2f} 0" offset="0 0 0"/>',
            "  </assemble>",
            "</config>",
        ]
    )


def compile_orca_3mf(
    parts: list[MeshPartInput],
    output_path: Path,
    assembly_name: str = "Print_Prep",
    bed_size: tuple[float, float] = (250.0, 250.0),
) -> dict[str, Any]:
    """Compile all Print_Prep parts into a single multi-part Orca-compatible .3mf ZIP."""
    if not parts:
        raise ValueError("Cannot compile .3mf with zero solid parts.")

    min_x = min_y = min_z = float("inf")
    max_x = max_y = float("-inf")

    for part in parts:
        if not part.vertices or not part.faces:
            raise ValueError(f"Part '{part.name}' contains empty mesh geometry.")
        for vx, vy, vz in part.vertices:
            if vx < min_x:
                min_x = vx
            if vx > max_x:
                max_x = vx
            if vy < min_y:
                min_y = vy
            if vy > max_y:
                max_y = vy
            if vz < min_z:
                min_z = vz

    shift_x = -(min_x + max_x) / 2.0
    shift_y = -(min_y + max_y) / 2.0
    shift_z = -min_z

    plate_center = (bed_size[0] / 2.0, bed_size[1] / 2.0)
    assembly_obj_id = len(parts) + 1

    object_chunks: list[str] = []
    total_triangles = 0

    for idx, part in enumerate(parts, start=1):
        total_triangles += len(part.faces)
        verts_xml = "\n".join(
            f'          <vertex x="{vx + shift_x:.4f}" y="{vy + shift_y:.4f}" z="{vz + shift_z:.4f}"/>'
            for vx, vy, vz in part.vertices
        )
        tris_xml = "\n".join(
            f'          <triangle v1="{f0}" v2="{f1}" v3="{f2}"/>'
            for f0, f1, f2 in part.faces
        )
        object_chunks.append(
            "\n".join(
                [
                    f'    <object id="{idx}" p:UUID="{_deterministic_uuid(idx)}" type="model">',
                    "      <mesh>",
                    "        <vertices>",
                    verts_xml,
                    "        </vertices>",
                    "        <triangles>",
                    tris_xml,
                    "        </triangles>",
                    "      </mesh>",
                    "    </object>",
                ]
            )
        )

    object_model_xml = "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">',
            '  <metadata name="BambuStudio:3mfVersion">1</metadata>',
            "  <resources>",
            *object_chunks,
            "  </resources>",
            "  <build/>",
            "</model>",
        ]
    )

    component_refs = "\n".join(
        f'        <component p:path="/3D/Objects/object_1.model" objectid="{idx}" p:UUID="{_deterministic_uuid(100 + idx)}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
        for idx in range(1, len(parts) + 1)
    )

    root_model_xml = "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">',
            '  <metadata name="Application">BambuStudio-02.08.01.55</metadata>',
            '  <metadata name="OrcaSlicer">2.5.3</metadata>',
            '  <metadata name="BambuStudio:3mfVersion">1</metadata>',
            f'  <metadata name="Title">{_xml_attr(assembly_name)}</metadata>',
            "  <resources>",
            f'    <object id="{assembly_obj_id}" p:UUID="{_deterministic_uuid(assembly_obj_id)}" type="model">',
            "      <components>",
            component_refs,
            "      </components>",
            "    </object>",
            "  </resources>",
            f'  <build p:UUID="{_deterministic_uuid(900)}">',
            f'    <item objectid="{assembly_obj_id}" p:UUID="{_deterministic_uuid(901)}" transform="1 0 0 0 1 0 0 0 1 {plate_center[0]:.2f} {plate_center[1]:.2f} 0" printable="1"/>',
            "  </build>",
            "</model>",
        ]
    )

    content_types_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
  <Default Extension="config" ContentType="text/xml"/>
</Types>
"""

    root_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

    model_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

    model_settings_xml = build_model_settings_xml(
        parts, assembly_name=assembly_name, plate_center=plate_center
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/_rels/3dmodel.model.rels", model_rels_xml)
        zf.writestr("3D/Objects/object_1.model", object_model_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)

    return {
        "output_path": str(output_path),
        "part_count": len(parts),
        "total_triangles": total_triangles,
        "ground_shift_mm": [
            round(shift_x, 4) + 0.0,
            round(shift_y, 4) + 0.0,
            round(shift_z, 4) + 0.0,
        ],
    }
