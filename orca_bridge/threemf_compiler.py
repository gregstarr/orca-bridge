"""Pure-Python binary STL reader & multi-part Orca Slicer .3mf OPC compiler.

Zero native/C-extension dependencies: parses binary (and ASCII / multi-solid ASCII)
millimeter STLs directly using Python's standard library, deduplicates shared vertices,
groups parts into independent Orca assemblies across one or more build plates, supports
instanced copies, exact bed XY preservation, multi-material filament maps, and layer
print pauses (Metadata/custom_gcode_per_layer.xml), and streams XML directly into a
valid Orca-native .3mf OPC archive.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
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
        "seam_position",
        "staggered_inner_seams",
        "detect_overhang_wall",
    }
)
OBJECT_LEVEL_ORCA_PREFIXES = (
    "support_",
    "tree_support_",
    "raft_",
    "brim_",
    "make_overhang_printable",
    "seam_slope_",
    "scarf_",
)
RESERVED_CONFIG_KEYS = frozenset(
    {
        "subtype",
        "name",
        "matrix",
        "extra_overrides",
        "orca_support_role",
        "orca_parent_id",
        "assembly",
        "orca_assembly",
        "exclude",
        "plate",
        "copies",
        "keep_bed_xy",
        "plate_origin_x",
        "plate_origin_y",
    }
)
THREEMF_SCHEMA_VERSION = "v4"
_TEXT_LABEL_KEYS = frozenset(
    {
        "name",
        "assembly",
        "orca_assembly",
        "orca_parent_id",
        "orca_support_role",
        "subtype",
    }
)
SECONDARY_SUPPORT_ROLES = frozenset({"base_flange", "interface_cap"})
VALID_ORCA_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")


def is_object_level_orca_key(key: str) -> bool:
    """Return True if an OrcaSlicer setting belongs on <object> (PrintObjectConfig)."""
    return key in OBJECT_LEVEL_ORCA_KEYS or any(
        key.startswith(prefix) for prefix in OBJECT_LEVEL_ORCA_PREFIXES
    )


Vertex = tuple[float, float, float]
Triangle = tuple[int, int, int]
AABB = tuple[float, float, float, float, float, float]


@dataclass
class MeshPartInput:
    name: str
    vertices: list[Vertex]
    faces: list[Triangle]
    orca_config: dict[str, Any]
    part_id: str = ""


@dataclass
class PrintPauseInput:
    owner_id: str
    z_mm: float
    note: str = "Print pause"
    mode: str = "at_face"
    offset_mm: float = 0.0
    custom_gcode: str = ""


@dataclass
class CompiledAssembly:
    name: str
    parts: list[MeshPartInput]
    plate_id: int = 1
    copies: int = 1
    keep_bed_xy: bool = False
    plate_origin_xy: tuple[float, float] | None = None


def read_stl_mesh(stl_path: Path) -> tuple[list[Vertex], list[Triangle]]:
    """Load a binary or ASCII STL file into indexed (vertices, faces) lists."""
    data = stl_path.read_bytes()
    if len(data) < 84:
        # Small ASCII STL files can be shorter than 84 bytes
        if data.lstrip()[:5].lower() == b"solid":
            return _parse_ascii_stl(data.decode("utf-8", errors="replace"))
        raise ValueError(f"STL file too small ({len(data)} bytes): {stl_path}")

    tri_count = struct.unpack_from("<I", data, 80)[0]
    expected_binary_len = 84 + tri_count * 50

    if expected_binary_len == len(data):
        return _parse_binary_stl(data, tri_count)

    # ASCII fallback if file starts with "solid"
    if data.lstrip()[:5].lower() == b"solid":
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
    isfinite = math.isfinite

    for _ in range(tri_count):
        vals = unpack(data, offset)
        offset += 50
        # vals[0:3] is normal; vals[3:12] are v1, v2, v3
        x0, y0, z0 = vals[3], vals[4], vals[5]
        x1, y1, z1 = vals[6], vals[7], vals[8]
        x2, y2, z2 = vals[9], vals[10], vals[11]
        if not (
            isfinite(x0)
            and isfinite(y0)
            and isfinite(z0)
            and isfinite(x1)
            and isfinite(y1)
            and isfinite(z1)
            and isfinite(x2)
            and isfinite(y2)
            and isfinite(z2)
        ):
            continue

        tri: list[int] = []
        for x, y, z in ((x0, y0, z0), (x1, y1, z1), (x2, y2, z2)):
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
    facet_invalid = False
    isfinite = math.isfinite

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if lower.startswith("vertex "):
            if facet_invalid:
                continue
            parts = stripped.split()
            if len(parts) >= 4:
                try:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                except ValueError:
                    facet_invalid = True
                    continue
                if not (isfinite(x) and isfinite(y) and isfinite(z)):
                    facet_invalid = True
                    continue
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
        elif lower.startswith("endfacet") or lower.startswith("facet"):
            cur = []
            facet_invalid = False
    return vertices, faces


def parse_multi_solid_ascii_stl(text: str) -> list[tuple[str, list[Vertex], list[Triangle]]]:
    """Parse a multi-solid ASCII STL into [(solid_name, vertices, faces), ...]."""
    solids: list[tuple[str, list[Vertex], list[Triangle]]] = []
    in_solid = False
    current_name = ""
    vert_index: dict[tuple[int, int, int], int] = {}
    vertices: list[Vertex] = []
    faces: list[Triangle] = []
    cur: list[int] = []
    facet_invalid = False
    isfinite = math.isfinite

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if lower == "solid" or lower.startswith("solid ") or lower.startswith("solid\t"):
            if in_solid and faces:
                solids.append((current_name, vertices, faces))
            in_solid = True
            current_name = stripped[5:].strip()
            vert_index = {}
            vertices = []
            faces = []
            cur = []
            facet_invalid = False
            continue
        if lower.startswith("endsolid"):
            if in_solid:
                solids.append((current_name, vertices, faces))
            in_solid = False
            current_name = ""
            vert_index = {}
            vertices = []
            faces = []
            cur = []
            facet_invalid = False
            continue
        if not in_solid:
            continue
        if lower.startswith("vertex "):
            if facet_invalid:
                continue
            parts = stripped.split()
            if len(parts) >= 4:
                try:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                except ValueError:
                    facet_invalid = True
                    continue
                if not (isfinite(x) and isfinite(y) and isfinite(z)):
                    facet_invalid = True
                    continue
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
        elif lower.startswith("endfacet") or lower.startswith("facet"):
            cur = []
            facet_invalid = False

    if in_solid and faces:
        solids.append((current_name, vertices, faces))
    return solids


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


def load_stl_part(
    name: str,
    stl_path: Path,
    orca_config: dict[str, Any],
    part_id: str = "",
) -> MeshPartInput:
    vertices, faces = read_stl_mesh(stl_path)
    return MeshPartInput(
        name=name,
        vertices=vertices,
        faces=faces,
        orca_config=dict(orca_config or {}),
        part_id=part_id,
    )


def _xml_attr(value: str) -> str:
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _deterministic_uuid(index: int) -> str:
    return f"{index:08x}-61cb-4c03-9d28-80fed5dfa1dc"


def _normalize_scalar_value(key: str, val: Any) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, float) and math.isfinite(val) and val.is_integer():
        return str(int(val))
    s = str(val).strip()
    if key not in _TEXT_LABEL_KEYS:
        low = s.lower()
        if low == "true":
            return "1"
        if low == "false":
            return "0"
    return s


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
        parsed[key] = _normalize_scalar_value(key, val)
    return parsed


def _normalized_part_config(part: MeshPartInput) -> dict[str, Any]:
    """Return a shallow copy of part.orca_config with booleans & extra_overrides normalized."""
    raw_cfg = part.orca_config or {}
    merged_cfg: dict[str, Any] = {}
    raw_extra: Any = None
    for k, v in raw_cfg.items():
        ks = str(k)
        if ks == "extra_overrides":
            raw_extra = v
            continue
        if v is None:
            merged_cfg[ks] = None
        else:
            merged_cfg[ks] = _normalize_scalar_value(ks, v)
    if isinstance(raw_extra, str) and raw_extra.strip():
        merged_cfg.update(parse_extra_overrides(raw_extra))
    return merged_cfg


def _get_cached_config(
    part: MeshPartInput,
    cfg_cache: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if cfg_cache is None:
        return _normalized_part_config(part)
    pid = id(part)
    cached = cfg_cache.get(pid)
    if cached is None:
        cached = _normalized_part_config(part)
        cfg_cache[pid] = cached
    return cached


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


def _parse_positive_int(val: Any, default: int = 1, maximum: int = 100) -> int:
    if val is None or str(val).strip() == "":
        return default
    try:
        parsed = int(float(str(val).strip()))
    except ValueError:
        return default
    return max(1, min(maximum, parsed))


def _is_primary_normal_part(cfg: dict[str, Any]) -> bool:
    subtype = str(cfg.get("subtype") or "normal_part")
    support_role = str(cfg.get("orca_support_role") or "")
    return subtype == "normal_part" and not support_role


def _explicit_assembly_name(cfg: dict[str, Any]) -> str:
    val = cfg.get("orca_assembly") or cfg.get("assembly") or ""
    return str(val).strip()


def _mesh_aabb(part: MeshPartInput) -> AABB:
    if not part.vertices:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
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
        if vz > max_z:
            max_z = vz
    return (min_x, min_y, min_z, max_x, max_y, max_z)


def _aabb_distance(a: AABB, b: AABB) -> float:
    dx = max(0.0, a[0] - b[3], b[0] - a[3])
    dy = max(0.0, a[1] - b[4], b[1] - a[4])
    dz = max(0.0, a[2] - b[5], b[2] - a[5])
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _aabb_intersection_volume(a: AABB, b: AABB) -> float:
    ix = min(a[3], b[3]) - max(a[0], b[0])
    iy = min(a[4], b[4]) - max(a[1], b[1])
    iz = min(a[5], b[5]) - max(a[2], b[2])
    if ix <= 0.0 or iy <= 0.0 or iz <= 0.0:
        return 0.0
    return ix * iy * iz


def _point_to_triangle_dist_sq(p: Vertex, a: Vertex, b: Vertex, c: Vertex) -> float:
    """Exact squared Euclidean distance from 3D point p to triangle (a, b, c) (Ericson)."""
    abx, aby, abz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    acx, acy, acz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    apx, apy, apz = p[0] - a[0], p[1] - a[1], p[2] - a[2]

    d1 = abx * apx + aby * apy + abz * apz
    d2 = acx * apx + acy * apy + acz * apz
    if d1 <= 0.0 and d2 <= 0.0:
        return apx * apx + apy * apy + apz * apz

    bpx, bpy, bpz = p[0] - b[0], p[1] - b[1], p[2] - b[2]
    d3 = abx * bpx + aby * bpy + abz * bpz
    d4 = acx * bpx + acy * bpy + acz * bpz
    if d3 >= 0.0 and d4 <= d3:
        return bpx * bpx + bpy * bpy + bpz * bpz

    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        v = d1 / (d1 - d3) if (d1 - d3) != 0.0 else 0.0
        qx = a[0] + v * abx - p[0]
        qy = a[1] + v * aby - p[1]
        qz = a[2] + v * abz - p[2]
        return qx * qx + qy * qy + qz * qz

    cpx, cpy, cpz = p[0] - c[0], p[1] - c[1], p[2] - c[2]
    d5 = abx * cpx + aby * cpy + abz * cpz
    d6 = acx * cpx + acy * cpy + acz * cpz
    if d6 >= 0.0 and d5 <= d6:
        return cpx * cpx + cpy * cpy + cpz * cpz

    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / (d2 - d6) if (d2 - d6) != 0.0 else 0.0
        qx = a[0] + w * acx - p[0]
        qy = a[1] + w * acy - p[1]
        qz = a[2] + w * acz - p[2]
        return qx * qx + qy * qy + qz * qz

    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        denom = (d4 - d3) + (d5 - d6)
        w = (d4 - d3) / denom if denom != 0.0 else 0.0
        qx = b[0] + w * (c[0] - b[0]) - p[0]
        qy = b[1] + w * (c[1] - b[1]) - p[1]
        qz = b[2] + w * (c[2] - b[2]) - p[2]
        return qx * qx + qy * qy + qz * qz

    denom = va + vb + vc
    if denom == 0.0:
        return apx * apx + apy * apy + apz * apz
    inv = 1.0 / denom
    v = vb * inv
    w = vc * inv
    qx = a[0] + abx * v + acx * w - p[0]
    qy = a[1] + aby * v + acy * w - p[1]
    qz = a[2] + abz * v + acz * w - p[2]
    return qx * qx + qy * qy + qz * qz


_PackedRayTri = tuple[Vertex, Vertex, Vertex, float, float, float, float, float]


class _YZRayGrid:
    """Coarse 2D Y-Z spatial bucket index for fast exact +X ray-casting."""

    def __init__(self, target: MeshPartInput, target_aabb: AABB, bins: int = 16) -> None:
        self.y0 = target_aabb[1]
        self.z0 = target_aabb[2]
        dy = max(target_aabb[4] - target_aabb[1], 1e-6)
        dz = max(target_aabb[5] - target_aabb[2], 1e-6)
        self.bins = bins
        self.inv_dy = bins / dy
        self.inv_dz = bins / dz
        buckets: list[list[_PackedRayTri]] = [[] for _ in range(bins * bins)]
        verts = target.vertices
        max_b = bins - 1

        for i0, i1, i2 in target.faces:
            a = verts[i0]
            b = verts[i1]
            c = verts[i2]
            max_x = max(a[0], b[0], c[0])
            min_y = min(a[1], b[1], c[1])
            max_y = max(a[1], b[1], c[1])
            min_z = min(a[2], b[2], c[2])
            max_z = max(a[2], b[2], c[2])
            entry: _PackedRayTri = (a, b, c, max_x, min_y, max_y, min_z, max_z)

            iy0 = max(0, min(max_b, int((min_y - self.y0) * self.inv_dy)))
            iy1 = max(0, min(max_b, int((max_y - self.y0) * self.inv_dy)))
            iz0 = max(0, min(max_b, int((min_z - self.z0) * self.inv_dz)))
            iz1 = max(0, min(max_b, int((max_z - self.z0) * self.inv_dz)))
            for iy in range(iy0, iy1 + 1):
                row = iy * bins
                for iz in range(iz0, iz1 + 1):
                    buckets[row + iz].append(entry)

        self.buckets = buckets

    def query(self, oy: float, oz: float) -> list[_PackedRayTri]:
        iy = max(0, min(self.bins - 1, int((oy - self.y0) * self.inv_dy)))
        iz = max(0, min(self.bins - 1, int((oz - self.z0) * self.inv_dz)))
        return self.buckets[iy * self.bins + iz]


def _point_inside_mesh(
    p: Vertex,
    target: MeshPartInput,
    target_aabb: AABB,
    ray_grid: _YZRayGrid | None = None,
) -> bool:
    """Odd-even +X ray-cast test (Möller–Trumbore) for closed triangle meshes."""
    px, py, pz = p
    if not (
        target_aabb[0] <= px <= target_aabb[3]
        and target_aabb[1] <= py <= target_aabb[4]
        and target_aabb[2] <= pz <= target_aabb[5]
    ):
        return False

    # Slight irrational offset avoids coplanar hits along axis-aligned edges/vertices
    oy = py + 1.37e-6
    oz = pz + 2.91e-6
    hits = 0

    if ray_grid is not None:
        candidates = ray_grid.query(oy, oz)
        for a, b, c, max_x, min_y, max_y, min_z, max_z in candidates:
            if max_x < px or min_y > oy or max_y < oy or min_z > oz or max_z < oz:
                continue
            e1x, e1y, e1z = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            e2x, e2y, e2z = c[0] - a[0], c[1] - a[1], c[2] - a[2]
            det = e1y * (-e2z) + e1z * e2y
            if abs(det) < 1e-12:
                continue
            inv_det = 1.0 / det
            sx, sy, sz = px - a[0], oy - a[1], oz - a[2]
            u = inv_det * (sy * (-e2z) + sz * e2y)
            if u < 0.0 or u > 1.0:
                continue
            qx = sy * e1z - sz * e1y
            qy = sz * e1x - sx * e1z
            qz = sx * e1y - sy * e1x
            v = inv_det * qx
            if v < 0.0 or (u + v) > 1.0:
                continue
            t = inv_det * (e2x * qx + e2y * qy + e2z * qz)
            if t > 0.0:
                hits += 1
        return (hits & 1) == 1

    verts = target.vertices
    for i0, i1, i2 in target.faces:
        a = verts[i0]
        b = verts[i1]
        c = verts[i2]
        if max(a[0], b[0], c[0]) < px:
            continue
        if min(a[1], b[1], c[1]) > oy or max(a[1], b[1], c[1]) < oy:
            continue
        if min(a[2], b[2], c[2]) > oz or max(a[2], b[2], c[2]) < oz:
            continue

        e1x, e1y, e1z = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        e2x, e2y, e2z = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        det = e1y * (-e2z) + e1z * e2y
        if abs(det) < 1e-12:
            continue
        inv_det = 1.0 / det
        sx, sy, sz = px - a[0], oy - a[1], oz - a[2]
        u = inv_det * (sy * (-e2z) + sz * e2y)
        if u < 0.0 or u > 1.0:
            continue
        qx = sy * e1z - sz * e1y
        qy = sz * e1x - sx * e1z
        qz = sx * e1y - sy * e1x
        v = inv_det * qx
        if v < 0.0 or (u + v) > 1.0:
            continue
        t = inv_det * (e2x * qx + e2y * qy + e2z * qz)
        if t > 0.0:
            hits += 1

    return (hits & 1) == 1


def _sample_part_points(part: MeshPartInput, aabb: AABB, max_samples: int = 48) -> list[Vertex]:
    center = (
        (aabb[0] + aabb[3]) * 0.5,
        (aabb[1] + aabb[4]) * 0.5,
        (aabb[2] + aabb[5]) * 0.5,
    )
    verts = part.vertices
    if not verts:
        return [center]
    if len(verts) <= max_samples:
        return [center, *verts]
    step = len(verts) / float(max_samples)
    sampled = [verts[int(i * step)] for i in range(max_samples)]
    return [center, *sampled]


def _mesh_proximity_score(
    companion: MeshPartInput,
    comp_aabb: AABB,
    target: MeshPartInput,
    target_aabb: AABB,
    search_pad: float,
    ray_grid_cache: dict[int, _YZRayGrid] | None = None,
) -> tuple[float, float, float]:
    """Return (min_dist, mean_dist, -intersection_vol) from companion to target mesh."""
    samples = _sample_part_points(companion, comp_aabb)
    inter_vol = _aabb_intersection_volume(comp_aabb, target_aabb)

    if not target.faces or not target.vertices:
        aabb_d = _aabb_distance(comp_aabb, target_aabb)
        return (aabb_d, aabb_d, -inter_vol)

    ray_grid: _YZRayGrid | None = None
    if len(target.faces) > 64:
        if ray_grid_cache is not None:
            tid = id(target)
            ray_grid = ray_grid_cache.get(tid)
            if ray_grid is None:
                ray_grid = _YZRayGrid(target, target_aabb)
                ray_grid_cache[tid] = ray_grid
        else:
            ray_grid = _YZRayGrid(target, target_aabb)

    # Filter target triangles to those near companion's expanded AABB (exact, no lossy striding)
    ex0, ey0, ez0 = comp_aabb[0] - search_pad, comp_aabb[1] - search_pad, comp_aabb[2] - search_pad
    ex1, ey1, ez1 = comp_aabb[3] + search_pad, comp_aabb[4] + search_pad, comp_aabb[5] + search_pad
    t_verts = target.vertices
    packed_tris: list[tuple[Vertex, Vertex, Vertex, float, float, float, float, float, float]] = []
    for i0, i1, i2 in target.faces:
        a = t_verts[i0]
        b = t_verts[i1]
        c = t_verts[i2]
        tx0 = min(a[0], b[0], c[0])
        tx1 = max(a[0], b[0], c[0])
        ty0 = min(a[1], b[1], c[1])
        ty1 = max(a[1], b[1], c[1])
        tz0 = min(a[2], b[2], c[2])
        tz1 = max(a[2], b[2], c[2])
        if tx1 < ex0 or tx0 > ex1 or ty1 < ey0 or ty0 > ey1 or tz1 < ez0 or tz0 > ez1:
            continue
        packed_tris.append((a, b, c, tx0, tx1, ty0, ty1, tz0, tz1))

    if not packed_tris:
        for i0, i1, i2 in target.faces:
            a = t_verts[i0]
            b = t_verts[i1]
            c = t_verts[i2]
            packed_tris.append(
                (
                    a,
                    b,
                    c,
                    min(a[0], b[0], c[0]),
                    max(a[0], b[0], c[0]),
                    min(a[1], b[1], c[1]),
                    max(a[1], b[1], c[1]),
                    min(a[2], b[2], c[2]),
                    max(a[2], b[2], c[2]),
                )
            )

    min_d = float("inf")
    sum_d = 0.0
    for pt in samples:
        if _point_inside_mesh(pt, target, target_aabb, ray_grid=ray_grid):
            d = 0.0
        else:
            px, py, pz = pt
            best_sq = float("inf")
            for a, b, c, tx0, tx1, ty0, ty1, tz0, tz1 in packed_tris:
                # Exact lower-bound AABB pruning skips distant triangles cheaply
                dx = tx0 - px if px < tx0 else (px - tx1 if px > tx1 else 0.0)
                dy = ty0 - py if py < ty0 else (py - ty1 if py > ty1 else 0.0)
                dz = tz0 - pz if pz < tz0 else (pz - tz1 if pz > tz1 else 0.0)
                if dx * dx + dy * dy + dz * dz >= best_sq:
                    continue
                d_sq = _point_to_triangle_dist_sq(pt, a, b, c)
                if d_sq < best_sq:
                    best_sq = d_sq
                    if best_sq <= 1e-10:
                        break
            d = math.sqrt(best_sq)
        if d < min_d:
            min_d = d
        sum_d += d

    mean_d = sum_d / max(1, len(samples))
    return (round(min_d, 5), round(mean_d, 5), -round(inter_vol, 5))


def _pick_best_target_index(
    companion: MeshPartInput,
    comp_aabb: AABB,
    targets: list[tuple[int, MeshPartInput, AABB]],
    ray_grid_cache: dict[int, _YZRayGrid] | None = None,
) -> int:
    """Choose the target index (from targets) closest to companion."""
    if len(targets) == 1:
        return targets[0][0]

    scored_aabb = [
        (_aabb_distance(comp_aabb, t_aabb), idx, t_part, t_aabb)
        for idx, t_part, t_aabb in targets
    ]
    scored_aabb.sort(key=lambda item: item[0])
    best_aabb_d = scored_aabb[0][0]

    # Fast path: one target is clearly closest by AABB distance alone
    if scored_aabb[1][0] > best_aabb_d + 3.0:
        return scored_aabb[0][1]

    # Disambiguate close/overlapping AABBs using exact point-in-mesh + point-to-triangle distance
    candidates = [item for item in scored_aabb if item[0] <= best_aabb_d + 3.0]
    search_pad = max(best_aabb_d + 5.0, 5.0)
    best_idx = candidates[0][1]
    best_score: tuple[float, float, float] | None = None

    for _, idx, t_part, t_aabb in candidates:
        score = _mesh_proximity_score(
            companion,
            comp_aabb,
            t_part,
            t_aabb,
            search_pad,
            ray_grid_cache=ray_grid_cache,
        )
        if best_score is None or score < best_score:
            best_score = score
            best_idx = idx

    return best_idx


def _finalize_assembly_routing(
    asm: CompiledAssembly,
    cfg_cache: dict[int, dict[str, Any]],
) -> None:
    """Resolve plate_id, copies, and keep_bed_xy for an assembly from its primary parts."""
    primary_cfgs = [
        _get_cached_config(p, cfg_cache)
        for p in asm.parts
        if _is_primary_normal_part(_get_cached_config(p, cfg_cache))
    ]
    all_cfgs = [_get_cached_config(p, cfg_cache) for p in asm.parts]
    source_cfgs = primary_cfgs or all_cfgs

    plate_id = 1
    for cfg in source_cfgs:
        if cfg.get("plate") not in (None, ""):
            plate_id = _parse_positive_int(cfg.get("plate"), default=1, maximum=36)
            break

    copies = 1
    for cfg in source_cfgs:
        if cfg.get("copies") not in (None, ""):
            copies = _parse_positive_int(cfg.get("copies"), default=1, maximum=100)
            break

    keep_bed_xy = any(_is_truthy(cfg.get("keep_bed_xy")) for cfg in source_cfgs)

    plate_origin_xy: tuple[float, float] | None = None
    for cfg in source_cfgs:
        if cfg.get("plate_origin_x") not in (None, "") or cfg.get("plate_origin_y") not in (None, ""):
            try:
                ox = float(str(cfg.get("plate_origin_x") or "0").strip())
                oy = float(str(cfg.get("plate_origin_y") or "0").strip())
                if math.isfinite(ox) and math.isfinite(oy):
                    plate_origin_xy = (ox, oy)
                    break
            except ValueError:
                pass

    asm.plate_id = plate_id
    asm.copies = copies
    asm.keep_bed_xy = keep_bed_xy
    asm.plate_origin_xy = plate_origin_xy


def group_parts_into_assemblies(
    parts: list[MeshPartInput],
    default_assembly_name: str = "Print_Prep",
    cfg_cache: dict[int, dict[str, Any]] | None = None,
) -> list[CompiledAssembly]:
    """Partition parts into one OrcaSlicer assembly per primary part with its companion parts.

    Primary parts (normal_part without an internal orca_support_role) each form their own
    top-level Orca <object> assembly so per-object settings (support_type, enable_support,
    counterbore_hole_bridging, etc.) can be edited independently in OrcaSlicer.

    Companion parts (modifier_part, negative_part, support_blocker, support_enforcer, and
    custom support bodies tagged with orca_support_role) are attached to their parent
    primary part's assembly via:
      1. Explicit 'assembly' / 'orca_assembly' override key (also lets users or Composite
         Parts group multiple primary parts into one shared assembly).
      2. Explicit 'orca_parent_id' matching a primary part's Onshape part_id.
      3. Automatic 3D geometric matching (AABB proximity + point-in-mesh / point-to-triangle
         disambiguation), with base_flange/interface_cap inheriting their touching smart_drum.
    """
    if not parts:
        return []

    local_cache = cfg_cache if cfg_cache is not None else {}
    cfgs = [_get_cached_config(p, local_cache) for p in parts]
    aabbs = [_mesh_aabb(p) for p in parts]

    primary_indices = [i for i, cfg in enumerate(cfgs) if _is_primary_normal_part(cfg)]
    if not primary_indices:
        asm = CompiledAssembly(name=default_assembly_name, parts=list(parts))
        _finalize_assembly_routing(asm, local_cache)
        return [asm]

    assemblies: list[CompiledAssembly] = []
    asm_by_explicit_name: dict[str, int] = {}
    asm_by_part_id: dict[str, int] = {}
    primary_targets: list[tuple[int, MeshPartInput, AABB]] = []
    ray_grid_cache: dict[int, _YZRayGrid] = {}

    for i in primary_indices:
        p = parts[i]
        explicit = _explicit_assembly_name(cfgs[i])
        if explicit and explicit in asm_by_explicit_name:
            asm_idx = asm_by_explicit_name[explicit]
            assemblies[asm_idx].parts.append(p)
        else:
            asm_idx = len(assemblies)
            asm_name = explicit or p.name or default_assembly_name
            assemblies.append(CompiledAssembly(name=asm_name, parts=[p]))
            if explicit:
                asm_by_explicit_name[explicit] = asm_idx
        if p.part_id:
            asm_by_part_id[p.part_id] = asm_idx
        primary_targets.append((asm_idx, p, aabbs[i]))

    primary_set = set(primary_indices)
    companion_indices = [i for i in range(len(parts)) if i not in primary_set]
    direct_companions: list[int] = []
    secondary_supports: list[int] = []
    for i in companion_indices:
        role = str(cfgs[i].get("orca_support_role") or "")
        if role in SECONDARY_SUPPORT_ROLES:
            secondary_supports.append(i)
        else:
            direct_companions.append(i)

    # Track printable normal_part companions that declare an explicit assembly name
    # (never create an orphan companion-only assembly containing zero printable parts)
    printable_explicit_names = {
        _explicit_assembly_name(cfgs[i])
        for i in companion_indices
        if str(cfgs[i].get("subtype") or "normal_part") == "normal_part"
        and _explicit_assembly_name(cfgs[i])
    }

    drum_targets: list[tuple[int, MeshPartInput, AABB]] = []

    def _resolve_explicit_or_parent(i: int) -> int | None:
        cfg = cfgs[i]
        explicit = _explicit_assembly_name(cfg)
        if explicit:
            if explicit in asm_by_explicit_name:
                return asm_by_explicit_name[explicit]
            for a_idx, asm in enumerate(assemblies):
                if asm.name == explicit:
                    asm_by_explicit_name[explicit] = a_idx
                    return a_idx
            # Only create a new assembly if at least one printable normal_part belongs to it
            if explicit in printable_explicit_names:
                new_idx = len(assemblies)
                assemblies.append(CompiledAssembly(name=explicit, parts=[]))
                asm_by_explicit_name[explicit] = new_idx
                return new_idx
        parent_id = str(cfg.get("orca_parent_id") or "").strip()
        if parent_id and parent_id in asm_by_part_id:
            return asm_by_part_id[parent_id]
        return None

    for i in direct_companions:
        asm_idx = _resolve_explicit_or_parent(i)
        if asm_idx is None:
            asm_idx = _pick_best_target_index(
                parts[i], aabbs[i], primary_targets, ray_grid_cache=ray_grid_cache
            )
        assemblies[asm_idx].parts.append(parts[i])
        if str(cfgs[i].get("orca_support_role") or "") == "smart_drum":
            drum_targets.append((asm_idx, parts[i], aabbs[i]))

    for i in secondary_supports:
        asm_idx = _resolve_explicit_or_parent(i)
        if asm_idx is None and drum_targets:
            best_drum_d = min(_aabb_distance(aabbs[i], d_aabb) for _, _, d_aabb in drum_targets)
            if best_drum_d <= 0.5:
                asm_idx = _pick_best_target_index(
                    parts[i], aabbs[i], drum_targets, ray_grid_cache=ray_grid_cache
                )
        if asm_idx is None:
            asm_idx = _pick_best_target_index(
                parts[i], aabbs[i], primary_targets, ray_grid_cache=ray_grid_cache
            )
        assemblies[asm_idx].parts.append(parts[i])

    active = [asm for asm in assemblies if asm.parts]
    for asm in active:
        _finalize_assembly_routing(asm, local_cache)
    return active


def _collect_object_level_overrides(
    normalized_parts: list[tuple[str, str, dict[str, Any]]],
) -> dict[str, str]:
    """Promote OrcaSlicer object-level settings onto the parent <object>.

    Precedence:
      1. Primary normal_part bodies (no internal orca_support_role).
         If multiple primary parts disagree on enable_support, "1" wins.
      2. Non-primary parts (e.g. support_enforcer / modifier_part) for keys
         not already set by primary parts, never allowing non-normal parts to
         force enable_support="0" on the parent assembly. Presence of any
         support_enforcer automatically promotes enable_support="1" unless a
         primary part explicitly set enable_support="0".
      3. Smart-support auxiliary normal_part bodies (orca_support_role set)
         only as a fallback when no higher-priority part set the key; never
         allowing them to force enable_support="0" when a primary part exists.
    """
    primary_overrides: dict[str, str] = {}
    secondary_overrides: dict[str, str] = {}
    auxiliary_overrides: dict[str, str] = {}

    has_primary_normal = any(
        subtype == "normal_part" and not support_role
        for subtype, support_role, _ in normalized_parts
    )
    has_support_enforcer = any(
        subtype == "support_enforcer" for subtype, _, _ in normalized_parts
    )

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
                # Never let smart drums / anti-wobble fins disable supports on a parent part's assembly
                if key == "enable_support" and val == "0" and has_primary_normal:
                    continue
                if key == "enable_support" and auxiliary_overrides.get("enable_support") == "1":
                    continue
                auxiliary_overrides[key] = val
            else:
                # Never allow blockers/enforcers/modifiers/negatives to disable object supports
                if key == "enable_support" and val == "0":
                    continue
                secondary_overrides[key] = val

    if has_support_enforcer and "enable_support" not in secondary_overrides:
        secondary_overrides["enable_support"] = "1"

    merged: dict[str, str] = {}
    merged.update(auxiliary_overrides)
    merged.update(secondary_overrides)
    merged.update(primary_overrides)
    return merged


def _resolve_object_extruder(
    normalized_parts: list[tuple[str, str, dict[str, Any]]],
) -> str:
    """Derive parent <object> extruder from primary normal_part's extruder (default '1')."""
    for subtype, support_role, cfg in normalized_parts:
        if subtype == "normal_part" and not support_role:
            ext = cfg.get("extruder")
            if ext not in (None, "", "0"):
                return str(ext)
    for subtype, _, cfg in normalized_parts:
        if subtype == "normal_part":
            ext = cfg.get("extruder")
            if ext not in (None, "", "0"):
                return str(ext)
    return "1"


def _assembly_bounds_and_ground_z(
    asm_parts: list[MeshPartInput],
    cfg_cache: dict[int, dict[str, Any]] | None = None,
) -> tuple[AABB, float]:
    """Return (overall_aabb, ground_min_z) for an assembly.

    Z grounding uses printable normal_part bodies so non-printable modifier/blocker
    shells that extend slightly below a part's bottom face never lift the part off Z = 0.
    """
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    printable_min_z = float("inf")

    for part in asm_parts:
        cfg = _get_cached_config(part, cfg_cache)
        is_printable = str(cfg.get("subtype") or "normal_part") == "normal_part"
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
            if vz > max_z:
                max_z = vz
            if is_printable and vz < printable_min_z:
                printable_min_z = vz

    ground_z = printable_min_z if math.isfinite(printable_min_z) else min_z
    return (min_x, min_y, min_z, max_x, max_y, max_z), ground_z


def _rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    gap: float = 0.0,
) -> bool:
    return not (
        a[2] + gap <= b[0]
        or b[2] + gap <= a[0]
        or a[3] + gap <= b[1]
        or b[3] + gap <= a[1]
    )


def _pack_copy_footprint(
    w: float,
    d: float,
    placed_rects: list[tuple[float, float, float, float]],
    bed_size: tuple[float, float],
    gap: float = 6.0,
) -> tuple[float, float]:
    """2D shelf packer placing an extra copy (w x d) on the bed without overlapping placed_rects."""
    bed_w, bed_d = bed_size
    margin = gap
    y = margin
    max_y_inside = max(margin, bed_d - margin - d)
    max_x_inside = max(margin, bed_w - margin - w)

    # Pass 1: try to fit cleanly inside the build plate
    for _ in range(200):
        if y > max_y_inside + 1e-6:
            break
        x = margin
        next_y = float("inf")
        while x <= max_x_inside + 1e-6:
            cand = (x, y, x + w, y + d)
            hit = None
            for r in placed_rects:
                if _rects_overlap(cand, r, gap=gap - 1e-4):
                    hit = r
                    break
            if hit is None:
                placed_rects.append(cand)
                return (x + w * 0.5, y + d * 0.5)
            x = hit[2] + gap
            if hit[3] + gap > y and hit[3] + gap < next_y:
                next_y = hit[3] + gap
        if math.isfinite(next_y) and next_y > y:
            y = next_y
        else:
            y += d + gap

    # Pass 2: bed is full -> place on a non-overlapping overflow shelf past existing rects
    top_y = max((r[3] for r in placed_rects), default=0.0)
    shelf_y = max(margin, top_y + gap)
    cand = (margin, shelf_y, margin + w, shelf_y + d)
    while any(_rects_overlap(cand, r, gap=gap - 1e-4) for r in placed_rects):
        cand = (cand[0] + w + gap, cand[1], cand[2] + w + gap, cand[3])
    placed_rects.append(cand)
    return ((cand[0] + cand[2]) * 0.5, (cand[1] + cand[3]) * 0.5)


def plate_world_origin(
    plate_id: int,
    bed_size: tuple[float, float],
    total_plates: int = 1,
) -> tuple[float, float]:
    """Return OrcaSlicer/BambuStudio PartPlateList world (x, y) origin for a 1-based plate_id.

    Matches OrcaSlicer's 2D plate-grid layout:
      cols = ceil(sqrt(total_plates))
      stride_x = bed_width * 1.2, stride_y = bed_depth * 1.2
      origin = (col * stride_x, -row * stride_y)

    Plate 1 sits at (0, 0); Plate 2 sits at (bed_w * 1.2, 0). Without this world offset
    on 3D/3dmodel.model <build><item>, OrcaSlicer collapses all objects onto Plate 1
    and rejects empty Plate 2+ when slicing.
    """
    idx = max(0, int(plate_id) - 1)
    n_plates = max(int(total_plates), int(plate_id), 1)
    if idx == 0 or n_plates <= 1:
        return (0.0, 0.0)
    cols = max(1, math.ceil(math.sqrt(n_plates)))
    col = idx % cols
    row = idx // cols
    return (col * bed_size[0] * 1.2, -row * bed_size[1] * 1.2)


def build_custom_gcode_per_layer_xml(
    pauses_by_plate: dict[int, list[dict[str, Any]]],
    plate_extruder_counts: dict[int, int] | None = None,
) -> str:
    """Build OrcaSlicer Metadata/custom_gcode_per_layer.xml for print pauses / custom layer G-code.

    OrcaSlicer BBS_3MF_Importer requires:
      - Root element <custom_gcodes_per_layer>
      - Each <plate> containing <plate_info id="..."/>, <layer .../> entries, and <mode value="..."/>
      - PausePrint: type="1", extra="<note>", gcode="pause_print"
      - Custom G-code: type="4", extra="<gcode>", gcode="<gcode>"
    """
    plate_blocks: list[str] = []
    for plate_id in sorted(pauses_by_plate.keys()):
        entries = pauses_by_plate[plate_id]
        if not entries:
            continue
        ext_count = (plate_extruder_counts or {}).get(plate_id, 1)
        mode_val = "MultiExtruder" if ext_count > 1 else "SingleExtruder"
        lines = [
            "  <plate>",
            f'    <plate_info id="{plate_id}"/>',
        ]
        for entry in entries:
            top_z = float(entry["top_z_mm"])
            note = str(entry.get("note") or "Print pause")
            custom_gcode = str(entry.get("custom_gcode") or "").strip()
            if custom_gcode:
                lines.append(
                    f'    <layer top_z="{top_z:.2f}" type="4" extruder="0" color="" '
                    f'extra="{_xml_attr(custom_gcode)}" gcode="{_xml_attr(custom_gcode)}"/>'
                )
            else:
                lines.append(
                    f'    <layer top_z="{top_z:.2f}" type="1" extruder="0" color="" '
                    f'extra="{_xml_attr(note)}" gcode="pause_print"/>'
                )
        lines.append(f'    <mode value="{mode_val}"/>')
        lines.append("  </plate>")
        plate_blocks.append("\n".join(lines))

    return "\n".join(
        [
            '<?xml version="1.0" encoding="utf-8"?>',
            "<custom_gcodes_per_layer>",
            *plate_blocks,
            "</custom_gcodes_per_layer>",
            "",
        ]
    )


def build_model_settings_xml(
    parts: list[MeshPartInput],
    assembly_name: str = "Print_Prep",
    plate_center: tuple[float, float] = (125.0, 125.0),
    assemblies: list[CompiledAssembly] | None = None,
    assembly_placements: list[tuple[float, float]] | None = None,
    assembly_instance_placements: list[list[tuple[float, float]]] | None = None,
    cfg_cache: dict[int, dict[str, Any]] | None = None,
    assembly_overrides_out: list[dict[str, str]] | None = None,
    assembly_extruders_out: list[str] | None = None,
) -> str:
    local_cache = cfg_cache if cfg_cache is not None else {}
    resolved_assemblies = (
        assemblies
        if assemblies is not None
        else group_parts_into_assemblies(
            parts, default_assembly_name=assembly_name, cfg_cache=local_cache
        )
    )
    total_parts = sum(len(asm.parts) for asm in resolved_assemblies)

    object_blocks: list[str] = []
    plate_instances: dict[int, list[str]] = {}
    plate_extruders: dict[int, set[int]] = {}
    assemble_item_blocks: list[str] = []

    part_id_cursor = 1
    identify_cursor = 101

    for a_idx, asm in enumerate(resolved_assemblies):
        assembly_obj_id = total_parts + 1 + a_idx
        part_blocks: list[str] = []
        normalized_parts: list[tuple[str, str, dict[str, Any]]] = []
        used_extruders_here: set[int] = set()

        for part in asm.parts:
            idx = part_id_cursor
            part_id_cursor += 1
            merged_cfg = _get_cached_config(part, local_cache)

            subtype = str(merged_cfg.get("subtype") or "normal_part")
            support_role = str(merged_cfg.get("orca_support_role") or "")
            normalized_parts.append((subtype, support_role, merged_cfg))

            ext_val = merged_cfg.get("extruder")
            if ext_val not in (None, "", "0"):
                try:
                    ext_int = int(float(str(ext_val)))
                    if ext_int >= 1:
                        used_extruders_here.add(ext_int)
                except ValueError:
                    pass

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
        object_extruder = _resolve_object_extruder(normalized_parts)
        try:
            obj_ext_int = int(float(object_extruder))
            if obj_ext_int >= 1:
                used_extruders_here.add(obj_ext_int)
        except ValueError:
            used_extruders_here.add(1)

        if assembly_overrides_out is not None:
            assembly_overrides_out.append(object_overrides)
        if assembly_extruders_out is not None:
            assembly_extruders_out.append(object_extruder)

        object_meta_lines = [
            f'    <metadata key="name" value="{_xml_attr(asm.name)}"/>',
            f'    <metadata key="extruder" value="{_xml_attr(object_extruder)}"/>',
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

        object_blocks.append(
            "\n".join(
                [
                    f'  <object id="{assembly_obj_id}" auto_drop="1">',
                    *object_meta_lines,
                    *part_blocks,
                    "  </object>",
                ]
            )
        )

        # Determine instance placements for this assembly
        if assembly_instance_placements is not None and a_idx < len(assembly_instance_placements):
            inst_list = assembly_instance_placements[a_idx]
        elif assembly_placements is not None and a_idx < len(assembly_placements):
            inst_list = [assembly_placements[a_idx]]
        else:
            inst_list = [plate_center] * max(1, asm.copies)

        plate_id = max(1, asm.plate_id)
        plate_extruders.setdefault(plate_id, set()).update(used_extruders_here or {1})
        inst_bucket = plate_instances.setdefault(plate_id, [])

        for inst_id, (px, py) in enumerate(inst_list):
            ident = identify_cursor
            identify_cursor += 1
            inst_bucket.append(
                "\n".join(
                    [
                        "    <model_instance>",
                        f'      <metadata key="object_id" value="{assembly_obj_id}"/>',
                        f'      <metadata key="instance_id" value="{inst_id}"/>',
                        f'      <metadata key="identify_id" value="{ident}"/>',
                        "    </model_instance>",
                    ]
                )
            )
            assemble_item_blocks.append(
                f'    <assemble_item object_id="{assembly_obj_id}" instance_id="{inst_id}" '
                f'transform="1 0 0 0 1 0 0 0 1 {px:.2f} {py:.2f} 0" offset="0 0 0"/>'
            )

    sorted_plate_ids = sorted(plate_instances.keys()) or [1]
    multi_plate = len(sorted_plate_ids) > 1
    plate_blocks: list[str] = []
    for pid in sorted_plate_ids:
        used_exts = plate_extruders.get(pid) or {1}
        max_ext = max(used_exts) if used_exts else 1
        filament_maps = " ".join(str(i) for i in range(1, max_ext + 1))
        filament_vol_maps = " ".join("0" for _ in range(max_ext))
        plater_name = f"{assembly_name} - Plate {pid}" if multi_plate else assembly_name
        plate_blocks.append(
            "\n".join(
                [
                    "  <plate>",
                    f'    <metadata key="plater_id" value="{pid}"/>',
                    f'    <metadata key="plater_name" value="{_xml_attr(plater_name)}"/>',
                    '    <metadata key="locked" value="false"/>',
                    '    <metadata key="filament_map_mode" value="Auto For Flush"/>',
                    f'    <metadata key="filament_maps" value="{filament_maps}"/>',
                    f'    <metadata key="filament_volume_maps" value="{filament_vol_maps}"/>',
                    *(plate_instances.get(pid) or []),
                    "  </plate>",
                ]
            )
        )

    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<config>",
            *object_blocks,
            *plate_blocks,
            "  <assemble>",
            *assemble_item_blocks,
            "  </assemble>",
            "</config>",
        ]
    )


def _is_project_preset_name(name: str) -> bool:
    """Return True if a preset name is empty or a project-embedded (.3mf) override."""
    cleaned = str(name or "").strip()
    if not cleaned:
        return True
    lower = cleaned.lower()
    if lower.endswith(".3mf)") or (cleaned.startswith("(") and cleaned.endswith(")")):
        return True
    return False


def _default_orca_conf_path() -> Path | None:
    """Return the platform-standard OrcaSlicer.conf path."""
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return Path(appdata) / "OrcaSlicer" / "OrcaSlicer.conf"
        return Path.home() / "AppData" / "Roaming" / "OrcaSlicer" / "OrcaSlicer.conf"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OrcaSlicer" / "OrcaSlicer.conf"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "OrcaSlicer" / "OrcaSlicer.conf"
    return Path.home() / ".config" / "OrcaSlicer" / "OrcaSlicer.conf"


def detect_active_orca_presets(conf_path: Path | None = None) -> dict[str, Any]:
    """Read OrcaSlicer.conf and return active non-project printer/process/filament preset IDs.

    Returns a dict with any discovered subset of:
      - ``printer_settings_id``: str
      - ``print_settings_id``: str
      - ``filament_settings_id``: list[str]

    Returns ``{}`` if OrcaSlicer.conf cannot be found, read, or parsed.
    """
    path = conf_path if conf_path is not None else _default_orca_conf_path()
    if path is None:
        return {}
    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace").lstrip()
    except OSError:
        return {}
    if not raw_text:
        return {}
    try:
        data, _ = json.JSONDecoder().raw_decode(raw_text)
    except (json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}

    presets = data.get("presets") if isinstance(data.get("presets"), dict) else {}
    machine = str(presets.get("machine") or "").strip()
    process = str(presets.get("print") or presets.get("process") or "").strip()
    filament = str(presets.get("filament") or "").strip()
    if _is_project_preset_name(machine):
        machine = ""
    if _is_project_preset_name(process):
        process = ""
    if _is_project_preset_name(filament):
        filament = ""

    orca_presets = data.get("orca_presets") if isinstance(data.get("orca_presets"), list) else []
    matched: dict[str, Any] | None = None
    if machine:
        for entry in orca_presets:
            if not isinstance(entry, dict):
                continue
            cand = str(entry.get("machine") or "").strip()
            if cand == machine and not _is_project_preset_name(cand):
                matched = entry
                break
    if matched is None:
        for entry in orca_presets:
            if not isinstance(entry, dict):
                continue
            cand = str(entry.get("machine") or "").strip()
            if not _is_project_preset_name(cand):
                matched = entry
                if not machine:
                    machine = cand
                break

    filaments: list[str] = []
    if matched is not None:
        if not process:
            cand_proc = str(matched.get("process") or matched.get("print") or "").strip()
            if not _is_project_preset_name(cand_proc):
                process = cand_proc
        # Collect primary "filament" plus numbered "filament_01", "filament_02", ...
        numbered: list[tuple[int, str]] = []
        primary_fil = str(matched.get("filament") or "").strip()
        if not _is_project_preset_name(primary_fil):
            numbered.append((0, primary_fil))
        for k, v in matched.items():
            if not isinstance(k, str) or not k.startswith("filament_"):
                continue
            suffix = k[len("filament_") :]
            if suffix.isdigit():
                val = str(v or "").strip()
                if not _is_project_preset_name(val):
                    numbered.append((int(suffix), val))
        numbered.sort(key=lambda item: item[0])
        filaments = [val for _, val in numbered]

    if not filaments and filament:
        filaments = [filament]

    result: dict[str, Any] = {}
    if machine:
        result["printer_settings_id"] = machine
    if process:
        result["print_settings_id"] = process
    if filaments:
        result["filament_settings_id"] = filaments
    return result


def compile_orca_3mf(
    parts: list[MeshPartInput],
    output_path: Path,
    assembly_name: str = "Print_Prep",
    bed_size: tuple[float, float] = (250.0, 250.0),
    pauses: list[PrintPauseInput] | None = None,
    project_presets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compile Print_Prep parts into an Orca-compatible .3mf with multi-plate, copies & pauses."""
    if not parts:
        raise ValueError("Cannot compile .3mf with zero solid parts.")

    cfg_cache: dict[int, dict[str, Any]] = {}
    active_parts: list[MeshPartInput] = []
    excluded_parts: list[str] = []

    for part in parts:
        cfg = _get_cached_config(part, cfg_cache)
        if _is_truthy(cfg.get("exclude")):
            excluded_parts.append(part.name)
            continue
        active_parts.append(part)

    if not active_parts:
        raise ValueError("Cannot compile .3mf with zero active parts (all parts excluded).")

    min_x = min_y = min_z = float("inf")
    max_x = max_y = float("-inf")
    printable_min_z = float("inf")

    for part in active_parts:
        if not part.vertices or not part.faces:
            raise ValueError(f"Part '{part.name}' contains empty mesh geometry.")
        cfg = _get_cached_config(part, cfg_cache)
        is_printable = str(cfg.get("subtype") or "normal_part") == "normal_part"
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
            if is_printable and vz < printable_min_z:
                printable_min_z = vz

    global_ground_z = printable_min_z if math.isfinite(printable_min_z) else min_z
    global_shift_x = -(min_x + max_x) / 2.0
    global_shift_y = -(min_y + max_y) / 2.0
    global_shift_z = -global_ground_z
    plate_center = (bed_size[0] / 2.0, bed_size[1] / 2.0)

    warnings: list[str] = []
    if not math.isfinite(printable_min_z):
        warnings.append("No printable normal_part bodies found (only modifiers/blockers).")

    assemblies = group_parts_into_assemblies(
        active_parts, default_assembly_name=assembly_name, cfg_cache=cfg_cache
    )
    total_parts = sum(len(asm.parts) for asm in assemblies)
    total_triangles = 0

    # Precompute per-assembly bounds & grounding
    asm_geom: list[tuple[AABB, float, float, float, float, float]] = []
    for asm in assemblies:
        asm_aabb, asm_ground_z = _assembly_bounds_and_ground_z(asm.parts, cfg_cache=cfg_cache)
        asm_cx = (asm_aabb[0] + asm_aabb[3]) / 2.0
        asm_cy = (asm_aabb[1] + asm_aabb[4]) / 2.0
        asm_w = max(0.0, asm_aabb[3] - asm_aabb[0])
        asm_d = max(0.0, asm_aabb[4] - asm_aabb[1])
        asm_geom.append((asm_aabb, asm_ground_z, asm_cx, asm_cy, asm_w, asm_d))

    # Group assembly indices by dense sequential plate_id (1..N) so sparse assignments
    # (e.g. plate=1 and plate=3) never leave an empty plate that breaks CLI `--slice 0`.
    raw_plate_ids = sorted({max(1, asm.plate_id) for asm in assemblies})
    plate_remap = {raw_pid: seq_pid for seq_pid, raw_pid in enumerate(raw_plate_ids, start=1)}
    for asm in assemblies:
        asm.plate_id = plate_remap[max(1, asm.plate_id)]

    plate_asm_indices: dict[int, list[int]] = {}
    for a_idx, asm in enumerate(assemblies):
        plate_asm_indices.setdefault(asm.plate_id, []).append(a_idx)

    assembly_instance_placements: list[list[tuple[float, float]]] = [[] for _ in assemblies]
    assembly_world_placements: list[list[tuple[float, float]]] = [[] for _ in assemblies]
    bed_w, bed_d = bed_size
    total_plates = len(plate_asm_indices)

    for plate_id in sorted(plate_asm_indices.keys()):
        a_indices = plate_asm_indices[plate_id]
        # Compute per-plate centering shift for non-keep_bed_xy assemblies
        auto_indices = [i for i in a_indices if not assemblies[i].keep_bed_xy]
        if auto_indices:
            p_min_x = min(asm_geom[i][0][0] for i in auto_indices)
            p_max_x = max(asm_geom[i][0][3] for i in auto_indices)
            p_min_y = min(asm_geom[i][0][1] for i in auto_indices)
            p_max_y = max(asm_geom[i][0][4] for i in auto_indices)
            p_shift_x = -(p_min_x + p_max_x) / 2.0
            p_shift_y = -(p_min_y + p_max_y) / 2.0
        else:
            p_shift_x = 0.0
            p_shift_y = 0.0

        # Evaluate positive-quadrant bed coordinates consistently across all free keep_bed_xy
        # assemblies on this plate (those without an explicit PrintPlateArrange plate_origin_xy)
        # so parts on the same bed never split between [0..bed] and [-bed/2..+bed/2] frames.
        free_keep_indices = [
            i for i in a_indices if assemblies[i].keep_bed_xy and assemblies[i].plate_origin_xy is None
        ]
        plate_keep_already_in_bed = bool(free_keep_indices) and all(
            asm_geom[i][0][0] >= -0.5
            and asm_geom[i][0][1] >= -0.5
            and asm_geom[i][0][3] <= bed_w + 0.5
            and asm_geom[i][0][4] <= bed_d + 0.5
            for i in free_keep_indices
        )

        placed_rects: list[tuple[float, float, float, float]] = []

        # Place instance 0 for every assembly on this plate first
        for i in a_indices:
            asm = assemblies[i]
            asm_aabb, _, asm_cx, asm_cy, asm_w, asm_d = asm_geom[i]
            if asm.keep_bed_xy:
                if asm.plate_origin_xy is not None:
                    px = plate_center[0] + (asm_cx - asm.plate_origin_xy[0])
                    py = plate_center[1] + (asm_cy - asm.plate_origin_xy[1])
                elif plate_keep_already_in_bed:
                    px, py = asm_cx, asm_cy
                else:
                    px = plate_center[0] + asm_cx
                    py = plate_center[1] + asm_cy
            else:
                px = plate_center[0] + (asm_cx + p_shift_x)
                py = plate_center[1] + (asm_cy + p_shift_y)

            assembly_instance_placements[i].append((px, py))
            placed_rects.append((px - asm_w * 0.5, py - asm_d * 0.5, px + asm_w * 0.5, py + asm_d * 0.5))

        # Pack extra copies (instance_id = 1..copies-1) cleanly with 6mm spacing
        for i in a_indices:
            asm = assemblies[i]
            if asm.copies <= 1:
                continue
            _, _, _, _, asm_w, asm_d = asm_geom[i]
            for _copy_idx in range(1, asm.copies):
                cx, cy = _pack_copy_footprint(asm_w, asm_d, placed_rects, bed_size, gap=6.0)
                assembly_instance_placements[i].append((cx, cy))

        # Convert plate-local coordinates into OrcaSlicer global plate-canvas coordinates
        origin_x, origin_y = plate_world_origin(plate_id, bed_size, total_plates=total_plates)
        for i in a_indices:
            assembly_world_placements[i] = [
                (px + origin_x, py + origin_y) for (px, py) in assembly_instance_placements[i]
            ]

        # Bed overflow check across all instances on this plate (plate-local [0..bed_w, 0..bed_d])
        for i in a_indices:
            asm = assemblies[i]
            _, _, _, _, asm_w, asm_d = asm_geom[i]
            for inst_id, (px, py) in enumerate(assembly_instance_placements[i]):
                x0, y0 = px - asm_w * 0.5, py - asm_d * 0.5
                x1, y1 = px + asm_w * 0.5, py + asm_d * 0.5
                if x0 < -0.5 or y0 < -0.5 or x1 > bed_w + 0.5 or y1 > bed_d + 0.5:
                    inst_label = f" (copy #{inst_id + 1})" if inst_id > 0 else ""
                    warnings.append(
                        f"Plate {plate_id}: '{asm.name}'{inst_label} extends outside "
                        f"{bed_w:.0f}x{bed_d:.0f}mm build plate "
                        f"(X=[{x0:.1f}..{x1:.1f}], Y=[{y0:.1f}..{y1:.1f}])."
                    )

    root_resource_blocks: list[str] = []
    build_item_lines: list[str] = []
    model_rel_lines: list[str] = []
    assemblies_summary: list[dict[str, Any]] = []
    owner_shift_map: dict[str, tuple[int, float, str]] = {}

    output_path.parent.mkdir(parents=True, exist_ok=True)
    part_id_cursor = 1
    build_uuid_cursor = 300001

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for a_idx, asm in enumerate(assemblies):
            file_num = a_idx + 1
            rel_target = f"/3D/Objects/object_{file_num}.model"
            zip_entry = f"3D/Objects/object_{file_num}.model"
            assembly_obj_id = total_parts + 1 + a_idx

            _, asm_ground_z, asm_cx, asm_cy, _, _ = asm_geom[a_idx]
            local_shift_x = -asm_cx
            local_shift_y = -asm_cy
            local_shift_z = -asm_ground_z

            component_ref_lines: list[str] = []
            asm_part_names: list[str] = []
            asm_part_ids: list[str] = []

            # Stream object model XML directly into ZipFile to keep peak RAM low
            with zf.open(zip_entry, "w") as obj_fh:
                obj_fh.write(
                    (
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<model unit="millimeter" xml:lang="en-US" '
                        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
                        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
                        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
                        'requiredextensions="p">\n'
                        '  <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
                        "  <resources>\n"
                    ).encode("utf-8")
                )

                for part in asm.parts:
                    pid = part_id_cursor
                    part_id_cursor += 1
                    total_triangles += len(part.faces)
                    asm_part_names.append(part.name)
                    if part.part_id:
                        asm_part_ids.append(part.part_id)
                        owner_shift_map[part.part_id] = (max(1, asm.plate_id), local_shift_z, asm.name)

                    obj_fh.write(
                        (
                            f'    <object id="{pid}" p:UUID="{_deterministic_uuid(pid)}" type="model">\n'
                            "      <mesh>\n"
                            "        <vertices>\n"
                        ).encode("utf-8")
                    )

                    # Write vertices in 2048-line chunks
                    v_buf: list[str] = []
                    for vx, vy, vz in part.vertices:
                        v_buf.append(
                            f'          <vertex x="{vx + local_shift_x:.4f}" y="{vy + local_shift_y:.4f}" z="{vz + local_shift_z:.4f}"/>\n'
                        )
                        if len(v_buf) >= 2048:
                            obj_fh.write("".join(v_buf).encode("utf-8"))
                            v_buf.clear()
                    if v_buf:
                        obj_fh.write("".join(v_buf).encode("utf-8"))
                        v_buf.clear()

                    obj_fh.write(b"        </vertices>\n        <triangles>\n")

                    t_buf: list[str] = []
                    for f0, f1, f2 in part.faces:
                        t_buf.append(f'          <triangle v1="{f0}" v2="{f1}" v3="{f2}"/>\n')
                        if len(t_buf) >= 2048:
                            obj_fh.write("".join(t_buf).encode("utf-8"))
                            t_buf.clear()
                    if t_buf:
                        obj_fh.write("".join(t_buf).encode("utf-8"))
                        t_buf.clear()

                    obj_fh.write(b"        </triangles>\n      </mesh>\n    </object>\n")

                    component_ref_lines.append(
                        f'        <component p:path="{rel_target}" objectid="{pid}" '
                        f'p:UUID="{_deterministic_uuid(100000 + pid)}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
                    )

                obj_fh.write(b"  </resources>\n  <build/>\n</model>\n")

            root_resource_blocks.append(
                "\n".join(
                    [
                        f'    <object id="{assembly_obj_id}" p:UUID="{_deterministic_uuid(200000 + assembly_obj_id)}" type="model">',
                        "      <components>",
                        *component_ref_lines,
                        "      </components>",
                        "    </object>",
                    ]
                )
            )

            inst_placements = assembly_instance_placements[a_idx]
            world_placements = assembly_world_placements[a_idx]
            for wx, wy in world_placements:
                build_item_lines.append(
                    f'    <item objectid="{assembly_obj_id}" p:UUID="{_deterministic_uuid(build_uuid_cursor)}" '
                    f'transform="1 0 0 0 1 0 0 0 1 {wx:.2f} {wy:.2f} 0" printable="1"/>'
                )
                build_uuid_cursor += 1

            model_rel_lines.append(
                f'  <Relationship Target="{rel_target}" Id="rel-{file_num}" '
                'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            )

            base_px, base_py = inst_placements[0]
            assemblies_summary.append(
                {
                    "name": asm.name,
                    "object_id": assembly_obj_id,
                    "plate_id": max(1, asm.plate_id),
                    "copies": max(1, asm.copies),
                    "keep_bed_xy": bool(asm.keep_bed_xy),
                    "parts": asm_part_names,
                    "part_ids": asm_part_ids,
                    "ground_shift_z_mm": round(local_shift_z, 4) + 0.0,
                    "plate_xy_mm": [round(base_px, 2) + 0.0, round(base_py, 2) + 0.0],
                    "instances": [
                        {
                            "instance_id": idx_i,
                            "plate_xy_mm": [round(ix, 2) + 0.0, round(iy, 2) + 0.0],
                        }
                        for idx_i, (ix, iy) in enumerate(inst_placements)
                    ],
                }
            )

        # Build model_settings.config & capture promoted object overrides + extruders
        # (<assemble_item> stores plate-local XY; 3D/3dmodel.model <build><item> stores world XY)
        asm_overrides_out: list[dict[str, str]] = []
        asm_extruders_out: list[str] = []
        model_settings_xml = build_model_settings_xml(
            active_parts,
            assembly_name=assembly_name,
            plate_center=plate_center,
            assemblies=assemblies,
            assembly_instance_placements=assembly_instance_placements,
            cfg_cache=cfg_cache,
            assembly_overrides_out=asm_overrides_out,
            assembly_extruders_out=asm_extruders_out,
        )
        for a_idx, summary in enumerate(assemblies_summary):
            summary["object_overrides"] = asm_overrides_out[a_idx] if a_idx < len(asm_overrides_out) else {}
            summary["extruder"] = asm_extruders_out[a_idx] if a_idx < len(asm_extruders_out) else "1"

        # Map & deduplicate print pauses onto their assemblies' grounded Z heights
        pauses_by_plate: dict[int, list[dict[str, Any]]] = {}
        resolved_pauses: list[dict[str, Any]] = []
        if pauses:
            for pause in pauses:
                owner_info = owner_shift_map.get(pause.owner_id)
                if owner_info is None:
                    if not pause.owner_id:
                        plate_id = min(plate_asm_indices.keys())
                        local_shift_z = global_shift_z
                        asm_label = assembly_name
                    else:
                        # Pause belonged to a hidden or excluded body
                        continue
                else:
                    plate_id, local_shift_z, asm_label = owner_info

                top_z = max(0.0, float(pause.z_mm) + local_shift_z + float(pause.offset_mm))
                plate_list = pauses_by_plate.setdefault(plate_id, [])

                # Deduplicate within 0.02mm on the same plate
                merged_existing = None
                for existing in plate_list:
                    if abs(existing["top_z_mm"] - top_z) <= 0.02:
                        merged_existing = existing
                        break

                note_str = str(pause.note or "Print pause").strip() or "Print pause"
                gcode_str = str(pause.custom_gcode or "").strip()
                if merged_existing is not None:
                    if note_str and note_str not in merged_existing["note"]:
                        merged_existing["note"] = f"{merged_existing['note']}; {note_str}"
                    if gcode_str and not merged_existing["custom_gcode"]:
                        merged_existing["custom_gcode"] = gcode_str
                else:
                    entry = {
                        "plate_id": plate_id,
                        "owner_id": pause.owner_id,
                        "assembly": asm_label,
                        "z_mm": round(float(pause.z_mm), 3) + 0.0,
                        "offset_mm": round(float(pause.offset_mm), 3) + 0.0,
                        "top_z_mm": round(top_z, 2) + 0.0,
                        "mode": str(pause.mode or "at_face"),
                        "note": note_str,
                        "custom_gcode": gcode_str,
                    }
                    plate_list.append(entry)

            for plate_id in sorted(pauses_by_plate.keys()):
                pauses_by_plate[plate_id].sort(key=lambda item: item["top_z_mm"])
                resolved_pauses.extend(pauses_by_plate[plate_id])

        root_model_xml = "\n".join(
            [
                '<?xml version="1.0" encoding="UTF-8"?>',
                '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">',
                '  <metadata name="Application">BambuStudio-02.08.01.55</metadata>',
                '  <metadata name="OrcaSlicer">2.5.3</metadata>',
                '  <metadata name="BambuStudio:3mfVersion">1</metadata>',
                f'  <metadata name="Title">{_xml_attr(assembly_name)}</metadata>',
                "  <resources>",
                *root_resource_blocks,
                "  </resources>",
                f'  <build p:UUID="{_deterministic_uuid(300000)}">',
                *build_item_lines,
                "  </build>",
                "</model>",
            ]
        )

        content_types_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
  <Default Extension="config" ContentType="text/xml"/>
  <Default Extension="xml" ContentType="text/xml"/>
</Types>
"""

        root_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

        model_rels_xml = "\n".join(
            [
                '<?xml version="1.0" encoding="UTF-8"?>',
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
                *model_rel_lines,
                "</Relationships>",
                "",
            ]
        )

        # Minimal project metadata so OrcaSlicer GUI recognizes this .3mf as a project
        # (creating all <plate> entries, preserving world plate offsets, and loading
        # Metadata/custom_gcode_per_layer.xml pauses). When active preset IDs are
        # supplied, reference them directly without extra option overrides so OrcaSlicer
        # keeps the user's real printer/process/filament presets instead of switching to
        # anonymous "(compiled.3mf)" project presets.
        plate_ext_counts: dict[int, int] = {}
        for pid_k, idxs_k in plate_asm_indices.items():
            exts_k: set[int] = set()
            for idx_a in idxs_k:
                try:
                    exts_k.add(int(float(assemblies_summary[idx_a].get("extruder", "1"))))
                except ValueError:
                    exts_k.add(1)
                for part in assemblies[idx_a].parts:
                    ev = _get_cached_config(part, cfg_cache).get("extruder")
                    if ev not in (None, "", "0"):
                        try:
                            ei = int(float(str(ev)))
                            if ei >= 1:
                                exts_k.add(ei)
                        except ValueError:
                            pass
            plate_ext_counts[pid_k] = max(exts_k) if exts_k else 1
        max_extruder_used = max(plate_ext_counts.values()) if plate_ext_counts else 1

        project_settings_payload: dict[str, Any] = {
            "from": "project",
            "name": "project_settings",
            "version": "02.08.01.55",
        }
        presets_in = project_presets if isinstance(project_presets, dict) else {}

        def _strip_outer_quotes(val: Any) -> str:
            s = str(val or "").strip()
            if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
                s = s[1:-1].replace('\\"', '"').replace("\\\\", "\\").strip()
            return s

        full_cfg = presets_in.get("full_config")
        if isinstance(full_cfg, dict) and full_cfg:
            for k, v in full_cfg.items():
                if not isinstance(k, str) or k in ("from", "name", "version") or v is None:
                    continue
                project_settings_payload[k] = v
            raw_fils = presets_in.get("filament_settings_id")
            if isinstance(raw_fils, (list, tuple)):
                clean_fils = [
                    _strip_outer_quotes(f)
                    for f in raw_fils
                    if _strip_outer_quotes(f) and not _is_project_preset_name(_strip_outer_quotes(f))
                ]
                if clean_fils and len(clean_fils) < max_extruder_used:
                    while len(clean_fils) < max_extruder_used:
                        clean_fils.append(clean_fils[0])
                    project_settings_payload["filament_settings_id"] = clean_fils
        else:
            printer_id = _strip_outer_quotes(presets_in.get("printer_settings_id"))
            print_id = _strip_outer_quotes(presets_in.get("print_settings_id"))
            raw_fils = presets_in.get("filament_settings_id")
            fil_ids: list[str] = []
            if isinstance(raw_fils, str):
                s_fil = _strip_outer_quotes(raw_fils)
                if s_fil:
                    fil_ids = [s_fil]
            elif isinstance(raw_fils, (list, tuple)):
                fil_ids = [
                    _strip_outer_quotes(f)
                    for f in raw_fils
                    if _strip_outer_quotes(f)
                ]

            if printer_id and not _is_project_preset_name(printer_id):
                project_settings_payload["printer_settings_id"] = printer_id
                for scalar_key in ("printer_model", "printer_variant", "printer_technology"):
                    sval = _strip_outer_quotes(presets_in.get(scalar_key))
                    if sval:
                        project_settings_payload[scalar_key] = sval
                for list_key in ("nozzle_diameter", "nozzle_type"):
                    raw_lv = presets_in.get(list_key)
                    if isinstance(raw_lv, str) and _strip_outer_quotes(raw_lv):
                        project_settings_payload[list_key] = [_strip_outer_quotes(raw_lv)]
                    elif isinstance(raw_lv, (list, tuple)):
                        cleaned_lv = [_strip_outer_quotes(x) for x in raw_lv if _strip_outer_quotes(x)]
                        if cleaned_lv:
                            project_settings_payload[list_key] = cleaned_lv
            else:
                project_settings_payload["printable_area"] = [
                    "0x0",
                    f"{bed_w:g}x0",
                    f"{bed_w:g}x{bed_d:g}",
                    f"0x{bed_d:g}",
                ]
            if print_id and not _is_project_preset_name(print_id):
                project_settings_payload["print_settings_id"] = print_id
            if fil_ids:
                clean_fils = [f for f in fil_ids if not _is_project_preset_name(f)]
                if clean_fils:
                    while len(clean_fils) < max_extruder_used:
                        clean_fils.append(clean_fils[0])
                    project_settings_payload["filament_settings_id"] = clean_fils
                    for fil_list_key in ("filament_colour", "filament_type"):
                        raw_flv = presets_in.get(fil_list_key)
                        cleaned_flv: list[str] = []
                        if isinstance(raw_flv, str) and _strip_outer_quotes(raw_flv):
                            cleaned_flv = [_strip_outer_quotes(raw_flv)]
                        elif isinstance(raw_flv, (list, tuple)):
                            cleaned_flv = [
                                _strip_outer_quotes(x) for x in raw_flv if _strip_outer_quotes(x)
                            ]
                        if cleaned_flv:
                            while len(cleaned_flv) < len(clean_fils):
                                cleaned_flv.append(cleaned_flv[0])
                            project_settings_payload[fil_list_key] = cleaned_flv[: len(clean_fils)]

        project_settings_json = json.dumps(project_settings_payload, indent=2) + "\n"
        slice_info_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<config>\n"
            "  <header>\n"
            '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
            '    <header_item key="X-BBL-Client-Version" value="02.08.01.55"/>\n'
            '    <header_item key="OrcaSlicer-Version" value="2.5.3"/>\n'
            "  </header>\n"
            "</config>\n"
        )

        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/_rels/3dmodel.model.rels", model_rels_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)
        zf.writestr("Metadata/project_settings.config", project_settings_json)
        zf.writestr("Metadata/slice_info.config", slice_info_xml)
        if resolved_pauses:
            custom_gcode_xml = build_custom_gcode_per_layer_xml(
                pauses_by_plate,
                plate_extruder_counts=plate_ext_counts,
            )
            zf.writestr("Metadata/custom_gcode_per_layer.xml", custom_gcode_xml)

    # Summarize plates for API & UI
    sorted_plates = sorted(plate_asm_indices.keys())
    multi_plate = len(sorted_plates) > 1
    plates_summary: list[dict[str, Any]] = []
    for pid in sorted_plates:
        idxs = plate_asm_indices[pid]
        p_exts: set[int] = set()
        inst_total = 0
        for i in idxs:
            inst_total += len(assembly_instance_placements[i])
            try:
                p_exts.add(int(float(assemblies_summary[i].get("extruder", "1"))))
            except ValueError:
                p_exts.add(1)
            for part in assemblies[i].parts:
                ev = _get_cached_config(part, cfg_cache).get("extruder")
                if ev not in (None, "", "0"):
                    try:
                        ei = int(float(str(ev)))
                        if ei >= 1:
                            p_exts.add(ei)
                    except ValueError:
                        pass
        plates_summary.append(
            {
                "plate_id": pid,
                "name": f"{assembly_name} - Plate {pid}" if multi_plate else assembly_name,
                "assembly_count": len(idxs),
                "instance_count": inst_total,
                "extruders": sorted(p_exts or {1}),
                "pauses": pauses_by_plate.get(pid, []),
            }
        )

    return {
        "output_path": str(output_path),
        "part_count": total_parts,
        "assembly_count": len(assemblies),
        "plate_count": len(plates_summary),
        "plates": plates_summary,
        "assemblies": assemblies_summary,
        "pauses": resolved_pauses,
        "excluded_parts": excluded_parts,
        "warnings": warnings,
        "total_triangles": total_triangles,
        "ground_shift_mm": [
            round(global_shift_x, 4) + 0.0,
            round(global_shift_y, 4) + 0.0,
            round(global_shift_z, 4) + 0.0,
        ],
    }
