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
class CompiledAssembly:
    name: str
    parts: list[MeshPartInput]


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


def _normalized_part_config(part: MeshPartInput) -> dict[str, Any]:
    """Return a shallow copy of part.orca_config with extra_overrides merged in."""
    merged_cfg: dict[str, Any] = dict(part.orca_config or {})
    raw_extra = merged_cfg.pop("extra_overrides", None)
    if isinstance(raw_extra, str) and raw_extra.strip():
        merged_cfg.update(parse_extra_overrides(raw_extra))
    return merged_cfg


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


def _point_inside_mesh(p: Vertex, target: MeshPartInput, target_aabb: AABB) -> bool:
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
    verts = target.vertices
    hits = 0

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
        # Ray direction D = (1, 0, 0), so H = D x E2 = (0, -e2z, e2y)
        det = e1y * (-e2z) + e1z * e2y
        if abs(det) < 1e-12:
            continue
        inv_det = 1.0 / det
        sx, sy, sz = px - a[0], oy - a[1], oz - a[2]
        u = inv_det * (sy * (-e2z) + sz * e2y)
        if u < 0.0 or u > 1.0:
            continue
        # Q = S x E1
        qx = sy * e1z - sz * e1y
        qy = sz * e1x - sx * e1z
        qz = sx * e1y - sy * e1x
        # D . Q = qx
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
) -> tuple[float, float, float]:
    """Return (min_dist, mean_dist, -intersection_vol) from companion to target mesh."""
    samples = _sample_part_points(companion, comp_aabb)
    inter_vol = _aabb_intersection_volume(comp_aabb, target_aabb)

    if not target.faces or not target.vertices:
        aabb_d = _aabb_distance(comp_aabb, target_aabb)
        return (aabb_d, aabb_d, -inter_vol)

    # Filter target triangles to those near companion's expanded AABB to stay fast on dense STLs
    ex0, ey0, ez0 = comp_aabb[0] - search_pad, comp_aabb[1] - search_pad, comp_aabb[2] - search_pad
    ex1, ey1, ez1 = comp_aabb[3] + search_pad, comp_aabb[4] + search_pad, comp_aabb[5] + search_pad
    t_verts = target.vertices
    near_tris: list[Triangle] = []
    for tri in target.faces:
        a = t_verts[tri[0]]
        b = t_verts[tri[1]]
        c = t_verts[tri[2]]
        if (
            max(a[0], b[0], c[0]) < ex0
            or min(a[0], b[0], c[0]) > ex1
            or max(a[1], b[1], c[1]) < ey0
            or min(a[1], b[1], c[1]) > ey1
            or max(a[2], b[2], c[2]) < ez0
            or min(a[2], b[2], c[2]) > ez1
        ):
            continue
        near_tris.append(tri)

    tris_to_check = near_tris if near_tris else target.faces
    if len(tris_to_check) > 600:
        step = len(tris_to_check) / 600.0
        tris_to_check = [tris_to_check[int(i * step)] for i in range(600)]

    min_d = float("inf")
    sum_d = 0.0
    for pt in samples:
        if _point_inside_mesh(pt, target, target_aabb):
            d = 0.0
        else:
            best_sq = float("inf")
            for i0, i1, i2 in tris_to_check:
                d_sq = _point_to_triangle_dist_sq(pt, t_verts[i0], t_verts[i1], t_verts[i2])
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
) -> int:
    """Choose the target index (from targets) closest to companion."""
    if len(targets) == 1:
        return targets[0][0]

    scored_aabb = [(_aabb_distance(comp_aabb, t_aabb), idx, t_part, t_aabb) for idx, t_part, t_aabb in targets]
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
        score = _mesh_proximity_score(companion, comp_aabb, t_part, t_aabb, search_pad)
        if best_score is None or score < best_score:
            best_score = score
            best_idx = idx

    return best_idx


def group_parts_into_assemblies(
    parts: list[MeshPartInput],
    default_assembly_name: str = "Print_Prep",
) -> list[CompiledAssembly]:
    """Partition parts into one OrcaSlicer assembly per primary part with its companion parts.

    Primary parts (normal_part without an internal orca_support_role) each form their own
    top-level Orca <object> assembly so per-object settings (support_type, enable_support,
    counterbore_hole_bridging, etc.) can be edited independently in OrcaSlicer.

    Companion parts (modifier_part, negative_part, support_blocker, support_enforcer, and
    custom support bodies tagged with orca_support_role) are attached to their parent
    primary part's assembly via:
      1. Explicit 'assembly' / 'orca_assembly' override key (also lets users manually group
         multiple primary parts into one shared assembly when desired).
      2. Explicit 'orca_parent_id' matching a primary part's Onshape part_id.
      3. Automatic 3D geometric matching (AABB proximity + point-in-mesh / point-to-triangle
         disambiguation), with base_flange/interface_cap inheriting their touching smart_drum.
    """
    if not parts:
        return []

    cfgs = [_normalized_part_config(p) for p in parts]
    aabbs = [_mesh_aabb(p) for p in parts]

    primary_indices = [i for i, cfg in enumerate(cfgs) if _is_primary_normal_part(cfg)]
    if not primary_indices:
        return [CompiledAssembly(name=default_assembly_name, parts=list(parts))]

    assemblies: list[CompiledAssembly] = []
    asm_by_explicit_name: dict[str, int] = {}
    asm_by_part_id: dict[str, int] = {}
    primary_targets: list[tuple[int, MeshPartInput, AABB]] = []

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

    companion_indices = [i for i in range(len(parts)) if i not in set(primary_indices)]
    direct_companions: list[int] = []
    secondary_supports: list[int] = []
    for i in companion_indices:
        role = str(cfgs[i].get("orca_support_role") or "")
        if role in SECONDARY_SUPPORT_ROLES:
            secondary_supports.append(i)
        else:
            direct_companions.append(i)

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
            asm_idx = _pick_best_target_index(parts[i], aabbs[i], primary_targets)
        assemblies[asm_idx].parts.append(parts[i])
        if str(cfgs[i].get("orca_support_role") or "") == "smart_drum":
            drum_targets.append((asm_idx, parts[i], aabbs[i]))

    for i in secondary_supports:
        asm_idx = _resolve_explicit_or_parent(i)
        if asm_idx is None and drum_targets:
            # Base flanges & interface caps sit directly on their smart_drum
            best_drum_d = min(_aabb_distance(aabbs[i], d_aabb) for _, _, d_aabb in drum_targets)
            if best_drum_d <= 0.5:
                asm_idx = _pick_best_target_index(parts[i], aabbs[i], drum_targets)
        if asm_idx is None:
            asm_idx = _pick_best_target_index(parts[i], aabbs[i], primary_targets)
        assemblies[asm_idx].parts.append(parts[i])

    return [asm for asm in assemblies if asm.parts]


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


def _assembly_bounds_and_ground_z(asm_parts: list[MeshPartInput]) -> tuple[AABB, float]:
    """Return (overall_aabb, ground_min_z) for an assembly.

    Z grounding uses printable normal_part bodies so non-printable modifier/blocker
    shells that extend slightly below a part's bottom face never lift the part off Z = 0.
    """
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    printable_min_z = float("inf")

    for part in asm_parts:
        cfg = _normalized_part_config(part)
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


def build_model_settings_xml(
    parts: list[MeshPartInput],
    assembly_name: str = "Print_Prep",
    plate_center: tuple[float, float] = (125.0, 125.0),
    assemblies: list[CompiledAssembly] | None = None,
    assembly_placements: list[tuple[float, float]] | None = None,
) -> str:
    resolved_assemblies = (
        assemblies
        if assemblies is not None
        else group_parts_into_assemblies(parts, default_assembly_name=assembly_name)
    )
    total_parts = sum(len(asm.parts) for asm in resolved_assemblies)

    object_blocks: list[str] = []
    model_instance_blocks: list[str] = []
    assemble_item_blocks: list[str] = []

    part_id_cursor = 1
    for a_idx, asm in enumerate(resolved_assemblies):
        assembly_obj_id = total_parts + 1 + a_idx
        part_blocks: list[str] = []
        normalized_parts: list[tuple[str, str, dict[str, Any]]] = []

        for part in asm.parts:
            idx = part_id_cursor
            part_id_cursor += 1
            merged_cfg = _normalized_part_config(part)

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
            f'    <metadata key="name" value="{_xml_attr(asm.name)}"/>',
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

        px, py = (
            assembly_placements[a_idx]
            if assembly_placements is not None and a_idx < len(assembly_placements)
            else plate_center
        )
        model_instance_blocks.append(
            "\n".join(
                [
                    "    <model_instance>",
                    f'      <metadata key="object_id" value="{assembly_obj_id}"/>',
                    '      <metadata key="instance_id" value="0"/>',
                    f'      <metadata key="identify_id" value="{101 + a_idx}"/>',
                    "    </model_instance>",
                ]
            )
        )
        assemble_item_blocks.append(
            f'    <assemble_item object_id="{assembly_obj_id}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 {px:.2f} {py:.2f} 0" offset="0 0 0"/>'
        )

    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<config>",
            *object_blocks,
            "  <plate>",
            '    <metadata key="plater_id" value="1"/>',
            f'    <metadata key="plater_name" value="{_xml_attr(assembly_name)}"/>',
            '    <metadata key="locked" value="false"/>',
            '    <metadata key="filament_map_mode" value="Auto For Flush"/>',
            '    <metadata key="filament_maps" value="1"/>',
            '    <metadata key="filament_volume_maps" value="0"/>',
            *model_instance_blocks,
            "  </plate>",
            "  <assemble>",
            *assemble_item_blocks,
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
    """Compile Print_Prep parts into an Orca-compatible .3mf with one assembly per primary part."""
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

    plate_shift_x = -(min_x + max_x) / 2.0
    plate_shift_y = -(min_y + max_y) / 2.0
    plate_shift_z = -min_z
    plate_center = (bed_size[0] / 2.0, bed_size[1] / 2.0)

    assemblies = group_parts_into_assemblies(parts, default_assembly_name=assembly_name)
    total_parts = sum(len(asm.parts) for asm in assemblies)
    total_triangles = 0

    object_model_files: list[tuple[str, str]] = []
    root_resource_blocks: list[str] = []
    build_item_lines: list[str] = []
    model_rel_lines: list[str] = []
    assembly_placements: list[tuple[float, float]] = []
    assemblies_summary: list[dict[str, Any]] = []

    part_id_cursor = 1
    for a_idx, asm in enumerate(assemblies):
        file_num = a_idx + 1
        rel_target = f"/3D/Objects/object_{file_num}.model"
        zip_entry = f"3D/Objects/object_{file_num}.model"
        assembly_obj_id = total_parts + 1 + a_idx

        asm_aabb, asm_ground_z = _assembly_bounds_and_ground_z(asm.parts)
        asm_cx = (asm_aabb[0] + asm_aabb[3]) / 2.0
        asm_cy = (asm_aabb[1] + asm_aabb[4]) / 2.0

        local_shift_x = -asm_cx
        local_shift_y = -asm_cy
        local_shift_z = -asm_ground_z

        place_x = plate_center[0] + (asm_cx + plate_shift_x)
        place_y = plate_center[1] + (asm_cy + plate_shift_y)
        assembly_placements.append((place_x, place_y))

        object_chunks: list[str] = []
        component_ref_lines: list[str] = []
        asm_part_names: list[str] = []

        for part in asm.parts:
            pid = part_id_cursor
            part_id_cursor += 1
            total_triangles += len(part.faces)
            asm_part_names.append(part.name)

            verts_xml = "\n".join(
                f'          <vertex x="{vx + local_shift_x:.4f}" y="{vy + local_shift_y:.4f}" z="{vz + local_shift_z:.4f}"/>'
                for vx, vy, vz in part.vertices
            )
            tris_xml = "\n".join(
                f'          <triangle v1="{f0}" v2="{f1}" v3="{f2}"/>'
                for f0, f1, f2 in part.faces
            )
            object_chunks.append(
                "\n".join(
                    [
                        f'    <object id="{pid}" p:UUID="{_deterministic_uuid(pid)}" type="model">',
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
            component_ref_lines.append(
                f'        <component p:path="{rel_target}" objectid="{pid}" p:UUID="{_deterministic_uuid(100000 + pid)}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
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
        object_model_files.append((zip_entry, object_model_xml))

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
        build_item_lines.append(
            f'    <item objectid="{assembly_obj_id}" p:UUID="{_deterministic_uuid(300001 + a_idx)}" transform="1 0 0 0 1 0 0 0 1 {place_x:.2f} {place_y:.2f} 0" printable="1"/>'
        )
        model_rel_lines.append(
            f'  <Relationship Target="{rel_target}" Id="rel-{file_num}" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        )
        assemblies_summary.append(
            {
                "name": asm.name,
                "object_id": assembly_obj_id,
                "parts": asm_part_names,
                "plate_xy_mm": [round(place_x, 2) + 0.0, round(place_y, 2) + 0.0],
            }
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

    model_settings_xml = build_model_settings_xml(
        parts,
        assembly_name=assembly_name,
        plate_center=plate_center,
        assemblies=assemblies,
        assembly_placements=assembly_placements,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/_rels/3dmodel.model.rels", model_rels_xml)
        for zip_entry, xml_text in object_model_files:
            zf.writestr(zip_entry, xml_text)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)

    return {
        "output_path": str(output_path),
        "part_count": total_parts,
        "assembly_count": len(assemblies),
        "assemblies": assemblies_summary,
        "total_triangles": total_triangles,
        "ground_shift_mm": [
            round(plate_shift_x, 4) + 0.0,
            round(plate_shift_y, 4) + 0.0,
            round(plate_shift_z, 4) + 0.0,
        ],
    }
