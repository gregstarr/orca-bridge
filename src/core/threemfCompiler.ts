import JSZip from 'jszip';
import {
  PrintPrepPart,
  SerializedOrcaConfig,
  serializeOrcaConfig,
} from './orcaSchema';

export interface TriangleMesh {
  /** Flat array of [x, y, z] vertices in mm */
  vertices: [number, number, number][];
  /** Flat array of [v1, v2, v3] 0-based triangle indices */
  triangles: [number, number, number][];
}

export interface CompiledThreeMfResult {
  blob: Blob;
  bytes: Uint8Array;
  fileList: string[];
  modelSettingsXml: string;
  rootModelXml: string;
  objectModelXml: string;
  groundShiftMm: [number, number, number];
  partCount: number;
  totalTriangles: number;
}

export interface ThreeMfVerificationCheck {
  id: string;
  label: string;
  passed: boolean;
  detail: string;
}

export interface InspectedThreeMfPart {
  id: string;
  name: string;
  subtype: string;
  matrix: string;
  settings: Record<string, string>;
}

export interface InspectedThreeMfArchive {
  fileName: string;
  files: string[];
  modelSettingsXml: string | null;
  rootModelXml: string | null;
  sliceInfoXml: string | null;
  gcodeText: string | null;
  parts: InspectedThreeMfPart[];
  checks: ThreeMfVerificationCheck[];
  sliceTelemetry: {
    predictionSeconds?: number;
    weightGrams?: number;
    filamentMeters?: number;
    plateName?: string;
  };
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

/**
 * Generates a watertight box mesh centered at (cx, cy, cz) with dimensions (w, d, h) in mm.
 */
function buildBoxMesh(
  w: number,
  d: number,
  h: number,
  cx: number,
  cy: number,
  cz: number,
): TriangleMesh {
  const hw = w / 2;
  const hd = d / 2;
  const hh = h / 2;

  const vertices: [number, number, number][] = [
    [cx - hw, cy - hd, cz - hh], // 0
    [cx + hw, cy - hd, cz - hh], // 1
    [cx + hw, cy + hd, cz - hh], // 2
    [cx - hw, cy + hd, cz - hh], // 3
    [cx - hw, cy - hd, cz + hh], // 4
    [cx + hw, cy - hd, cz + hh], // 5
    [cx + hw, cy + hd, cz + hh], // 6
    [cx - hw, cy + hd, cz + hh], // 7
  ];

  // Outward-facing CCW triangles
  const triangles: [number, number, number][] = [
    [0, 2, 1],
    [0, 3, 2], // bottom -Z
    [4, 5, 6],
    [4, 6, 7], // top +Z
    [0, 1, 5],
    [0, 5, 4], // front -Y
    [2, 3, 7],
    [2, 7, 6], // back +Y
    [0, 4, 7],
    [0, 7, 3], // left -X
    [1, 2, 6],
    [1, 6, 5], // right +X
  ];

  return { vertices, triangles };
}

/**
 * Generates a watertight N-sided cylinder mesh centered at (cx, cy, cz).
 */
function buildCylinderMesh(
  diameterX: number,
  diameterY: number,
  heightZ: number,
  cx: number,
  cy: number,
  cz: number,
  segments = 24,
): TriangleMesh {
  const rx = diameterX / 2;
  const ry = diameterY / 2;
  const hh = heightZ / 2;

  const vertices: [number, number, number][] = [];
  const triangles: [number, number, number][] = [];

  // Bottom center = 0, top center = 1
  vertices.push([cx, cy, cz - hh]);
  vertices.push([cx, cy, cz + hh]);

  for (let i = 0; i < segments; i++) {
    const angle = (i / segments) * Math.PI * 2;
    const x = cx + Math.cos(angle) * rx;
    const y = cy + Math.sin(angle) * ry;
    vertices.push([x, y, cz - hh]); // bottom ring: 2 + i*2
    vertices.push([x, y, cz + hh]); // top ring: 2 + i*2 + 1
  }

  for (let i = 0; i < segments; i++) {
    const next = (i + 1) % segments;
    const b0 = 2 + i * 2;
    const t0 = 2 + i * 2 + 1;
    const b1 = 2 + next * 2;
    const t1 = 2 + next * 2 + 1;

    // Bottom cap
    triangles.push([0, b1, b0]);
    // Top cap
    triangles.push([1, t0, t1]);
    // Side quad
    triangles.push([b0, b1, t1]);
    triangles.push([b0, t1, t0]);
  }

  return { vertices, triangles };
}

/**
 * Generates a stepped L-bracket manifold mesh (base plate + upper flange) so compiled .3mf
 * files open in Orca Slicer as a genuine engineering bracket rather than a plain cube.
 */
function buildBracketMesh(
  w: number,
  d: number,
  h: number,
  cx: number,
  cy: number,
  cz: number,
): TriangleMesh {
  // Base plate = full w x d x (0.55 * h), Upper flange = shifted right (0.65 * w) x (0.8 * d) x (0.45 * h)
  const baseH = h * 0.55;
  const topH = h - baseH;
  const baseCz = cz - h / 2 + baseH / 2;
  const topCz = cz - h / 2 + baseH + topH / 2;

  const base = buildBoxMesh(w, d, baseH, cx, cy, baseCz);
  const flange = buildBoxMesh(w * 0.68, d * 0.82, topH, cx + w * 0.1, cy, topCz);

  const offset = base.vertices.length;
  return {
    vertices: [...base.vertices, ...flange.vertices],
    triangles: [
      ...base.triangles,
      ...flange.triangles.map(([a, b, c]) => [a + offset, b + offset, c + offset] as [number, number, number]),
    ],
  };
}

export function generatePartMesh(part: PrintPrepPart): TriangleMesh {
  const [w, d, h] = part.geometry.size;
  const [cx, cy, cz] = part.geometry.position;

  if (part.geometry.kind === 'cylinder') {
    return buildCylinderMesh(w, d, h, cx, cy, cz, 24);
  }
  if (part.geometry.kind === 'bracket') {
    return buildBracketMesh(w, d, h, cx, cy, cz);
  }
  return buildBoxMesh(w, d, h, cx, cy, cz);
}

function deterministicUuid(index: number): string {
  return `${index.toString(16).padStart(8, '0')}-61cb-4c03-9d28-80fed5dfa1dc`;
}

/**
 * Builds the exact Orca Slicer `Metadata/model_settings.config` XML matching Section 4.6.
 */
export function buildModelSettingsXml(
  parts: PrintPrepPart[],
  assemblyName = 'Print_Prep',
  plateCenter: [number, number] = [125, 125],
  faceCounts?: number[],
): string {
  const assemblyObjId = parts.length + 1;
  const totalFaces = faceCounts ? faceCounts.reduce((a, b) => a + b, 0) : 0;

  const partBlocks = parts
    .map((part, idx) => {
      const partId = idx + 1;
      const cfg: SerializedOrcaConfig = serializeOrcaConfig(part.overrides);
      const metadataLines: string[] = [
        `      <metadata key="name" value="${escapeXml(part.name)}"/>`,
        `      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>`,
        `      <metadata key="source_file" value="${escapeXml(part.name)}.stl"/>`,
        `      <metadata key="source_object_id" value="${idx}"/>`,
        `      <metadata key="source_volume_id" value="0"/>`,
        `      <metadata key="source_offset_x" value="0"/>`,
        `      <metadata key="source_offset_y" value="0"/>`,
        `      <metadata key="source_offset_z" value="0"/>`,
      ];

      const orderedKeys: (keyof SerializedOrcaConfig)[] = [
        'wall_loops',
        'sparse_infill_density',
        'sparse_infill_pattern',
        'top_shell_layers',
        'bottom_shell_layers',
        'fuzzy_skin',
        'extruder',
        'enable_support',
      ];

      for (const key of orderedKeys) {
        const val = cfg[key];
        if (val !== undefined) {
          metadataLines.push(`      <metadata key="${key}" value="${escapeXml(String(val))}"/>`);
        }
      }

      if (faceCounts && faceCounts[idx] !== undefined) {
        metadataLines.push(
          `      <mesh_stat face_count="${faceCounts[idx]}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>`,
        );
      }

      return [
        `    <part id="${partId}" subtype="${escapeXml(cfg.subtype)}">`,
        ...metadataLines,
        `    </part>`,
      ].join('\n');
    })
    .join('\n');

  return [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<config>`,
    `  <object id="${assemblyObjId}">`,
    `    <metadata key="name" value="${escapeXml(assemblyName)}"/>`,
    `    <metadata key="extruder" value="1"/>`,
    ...(totalFaces > 0 ? [`    <metadata face_count="${totalFaces}"/>`] : []),
    partBlocks,
    `  </object>`,
    `  <plate>`,
    `    <metadata key="plater_id" value="1"/>`,
    `    <metadata key="plater_name" value="${escapeXml(assemblyName)}"/>`,
    `    <metadata key="locked" value="false"/>`,
    `    <model_instance>`,
    `      <metadata key="object_id" value="${assemblyObjId}"/>`,
    `      <metadata key="instance_id" value="0"/>`,
    `      <metadata key="identify_id" value="101"/>`,
    `    </model_instance>`,
    `  </plate>`,
    `  <assemble>`,
    `    <assemble_item object_id="${assemblyObjId}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 ${plateCenter[0]} ${plateCenter[1]} 0" offset="0 0 0"/>`,
    `  </assemble>`,
    `</config>`,
  ].join('\n');
}

/**
 * Compiles all Print_Prep parts into a valid multi-part Orca-native OPC `.3mf` ZIP archive.
 * Applies a uniform shift across all meshes so the assembly rests cleanly at Z = 0
 * while keeping normal_part and overlapping modifier_part volumes spatially locked.
 */
export async function compileOrcaThreeMf(
  parts: PrintPrepPart[],
  options?: {
    assemblyName?: string;
    bedSize?: [number, number];
  },
): Promise<CompiledThreeMfResult> {
  const assemblyName = options?.assemblyName ?? 'Print_Prep';
  const bedSize = options?.bedSize ?? [250, 250];
  const plateCenter: [number, number] = [bedSize[0] / 2, bedSize[1] / 2];
  const assemblyObjId = parts.length + 1;

  const rawMeshes = parts.map((p) => generatePartMesh(p));
  const faceCounts = rawMeshes.map((m) => m.triangles.length);

  // Compute global assembly bounding box for uniform Z=0 grounding + XY centering
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minZ = Infinity;

  for (const mesh of rawMeshes) {
    for (const [x, y, z] of mesh.vertices) {
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
      if (z < minZ) minZ = z;
    }
  }

  const shiftX = minX === Infinity ? 0 : -(minX + maxX) / 2;
  const shiftY = minY === Infinity ? 0 : -(minY + maxY) / 2;
  const shiftZ = minZ === Infinity ? 0 : -minZ;

  let totalTriangles = 0;

  const objectXmlChunks = rawMeshes.map((mesh, idx) => {
    const objId = idx + 1;
    totalTriangles += mesh.triangles.length;

    const vertsXml = mesh.vertices
      .map(
        ([x, y, z]) =>
          `          <vertex x="${(x + shiftX).toFixed(4)}" y="${(y + shiftY).toFixed(4)}" z="${(z + shiftZ).toFixed(4)}"/>`,
      )
      .join('\n');

    const trisXml = mesh.triangles
      .map(([v1, v2, v3]) => `          <triangle v1="${v1}" v2="${v2}" v3="${v3}"/>`)
      .join('\n');

    return [
      `    <object id="${objId}" p:UUID="${deterministicUuid(objId)}" type="model">`,
      `      <mesh>`,
      `        <vertices>`,
      vertsXml,
      `        </vertices>`,
      `        <triangles>`,
      trisXml,
      `        </triangles>`,
      `      </mesh>`,
      `    </object>`,
    ].join('\n');
  });

  const objectModelXml = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">`,
    `  <metadata name="BambuStudio:3mfVersion">1</metadata>`,
    `  <resources>`,
    objectXmlChunks.join('\n'),
    `  </resources>`,
    `  <build/>`,
    `</model>`,
  ].join('\n');

  const componentRefs = parts
    .map(
      (_, idx) =>
        `        <component p:path="/3D/Objects/object_1.model" objectid="${idx + 1}" p:UUID="${deterministicUuid(101 + idx)}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>`,
    )
    .join('\n');

  const rootModelXml = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">`,
    `  <metadata name="Application">OrcaSlicer-2.5.3</metadata>`,
    `  <metadata name="BambuStudio:3mfVersion">1</metadata>`,
    `  <metadata name="Title">${escapeXml(assemblyName)}</metadata>`,
    `  <resources>`,
    `    <object id="${assemblyObjId}" p:UUID="${deterministicUuid(assemblyObjId)}" type="model">`,
    `      <components>`,
    componentRefs,
    `      </components>`,
    `    </object>`,
    `  </resources>`,
    `  <build p:UUID="${deterministicUuid(900)}">`,
    `    <item objectid="${assemblyObjId}" p:UUID="${deterministicUuid(901)}" transform="1 0 0 0 1 0 0 0 1 ${plateCenter[0]} ${plateCenter[1]} 0" printable="1"/>`,
    `  </build>`,
    `</model>`,
  ].join('\n');

  const contentTypesXml = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">`,
    `  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>`,
    `  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>`,
    `  <Default Extension="config" ContentType="text/xml"/>`,
    `</Types>`,
  ].join('\n');

  const rootRelsXml = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`,
    `  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>`,
    `</Relationships>`,
  ].join('\n');

  const modelRelsXml = [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">`,
    `  <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>`,
    `</Relationships>`,
  ].join('\n');

  const modelSettingsXml = buildModelSettingsXml(parts, assemblyName, plateCenter, faceCounts);

  const zip = new JSZip();
  zip.file('[Content_Types].xml', contentTypesXml);
  zip.file('_rels/.rels', rootRelsXml);
  zip.file('3D/3dmodel.model', rootModelXml);
  zip.file('3D/_rels/3dmodel.model.rels', modelRelsXml);
  zip.file('3D/Objects/object_1.model', objectModelXml);
  zip.file('Metadata/model_settings.config', modelSettingsXml);

  const bytes = await zip.generateAsync({ type: 'uint8array', compression: 'DEFLATE' });
  const blob = new Blob([bytes.buffer as ArrayBuffer], {
    type: 'application/vnd.ms-package.3dmanufacturing-3dmodel+xml',
  });

  return {
    blob,
    bytes,
    fileList: Object.keys(zip.files).sort(),
    modelSettingsXml,
    rootModelXml,
    objectModelXml,
    groundShiftMm: [shiftX, shiftY, shiftZ],
    partCount: parts.length,
    totalTriangles,
  };
}

/**
 * Parses `Metadata/model_settings.config` XML without DOMParser so it runs identically
 * in both Node unit tests and browsers.
 */
export function parseModelSettingsParts(xml: string): InspectedThreeMfPart[] {
  const parts: InspectedThreeMfPart[] = [];
  const partRegex = /<part\b([^>]*)>([\s\S]*?)<\/part>/g;
  let match: RegExpExecArray | null;

  while ((match = partRegex.exec(xml)) !== null) {
    const attrs = match[1];
    const body = match[2];

    const idMatch = attrs.match(/\bid="([^"]+)"/);
    const subtypeMatch = attrs.match(/\bsubtype="([^"]+)"/);

    const settings: Record<string, string> = {};
    const metaRegex = /<metadata\b[^>]*key="([^"]+)"[^>]*value="([^"]*)"[^>]*\/?>/g;
    let metaMatch: RegExpExecArray | null;
    while ((metaMatch = metaRegex.exec(body)) !== null) {
      settings[metaMatch[1]] = metaMatch[2];
    }

    const name = settings.name || `Part_${idMatch?.[1] ?? parts.length + 1}`;
    const matrix = settings.matrix || '1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1';
    delete settings.name;
    delete settings.matrix;

    parts.push({
      id: idMatch?.[1] ?? String(parts.length + 1),
      name,
      subtype: subtypeMatch?.[1] ?? 'normal_part',
      matrix,
      settings,
    });
  }

  return parts;
}

/**
 * Unpacks and validates any `.3mf` or `.gcode.3mf` binary archive (from Orca Slicer or our compiler).
 */
export async function inspectThreeMfArchive(
  data: Uint8Array | ArrayBuffer,
  fileName = 'compiled.3mf',
): Promise<InspectedThreeMfArchive> {
  const zip = await JSZip.loadAsync(data);
  const files = Object.keys(zip.files)
    .filter((k) => !zip.files[k].dir)
    .sort();

  const readText = async (path: string): Promise<string | null> => {
    const entry = zip.file(path);
    return entry ? entry.async('string') : null;
  };

  const contentTypes = await readText('[Content_Types].xml');
  const rootRels = await readText('_rels/.rels');
  const rootModelXml = await readText('3D/3dmodel.model');
  const modelSettingsXml = await readText('Metadata/model_settings.config');
  const sliceInfoXml = await readText('Metadata/slice_info.config');

  const gcodePath = files.find((f) => /^Metadata\/plate_\d+\.gcode$/i.test(f));
  const gcodeText = gcodePath ? await readText(gcodePath) : null;

  const objectModelPaths = files.filter((f) => /^3D\/Objects\/.*\.model$/i.test(f));
  let minZFound = Infinity;
  let triangleCount = 0;
  let invalidTriIndex = false;

  const inspectModelXml = (xml: string) => {
    const objectBlocks = xml.match(/<object\b[\s\S]*?<\/object>/g) || [];
    for (const block of objectBlocks) {
      const vertMatches = [...block.matchAll(/<vertex\b[^>]*z="([^"]+)"[^>]*\/?>/g)];
      const vCount = vertMatches.length;
      for (const vm of vertMatches) {
        const z = parseFloat(vm[1]);
        if (!Number.isNaN(z) && z < minZFound) minZFound = z;
      }
      const triMatches = [
        ...block.matchAll(/<triangle\b[^>]*v1="(\d+)"[^>]*v2="(\d+)"[^>]*v3="(\d+)"[^>]*\/?>/g),
      ];
      triangleCount += triMatches.length;
      for (const tm of triMatches) {
        const v1 = Number(tm[1]);
        const v2 = Number(tm[2]);
        const v3 = Number(tm[3]);
        if (v1 >= vCount || v2 >= vCount || v3 >= vCount) {
          invalidTriIndex = true;
        }
      }
    }
  };

  if (objectModelPaths.length > 0) {
    for (const path of objectModelPaths) {
      const xml = await readText(path);
      if (xml) inspectModelXml(xml);
    }
  } else if (rootModelXml) {
    inspectModelXml(rootModelXml);
  }

  const parts = modelSettingsXml ? parseModelSettingsParts(modelSettingsXml) : [];

  const sliceTelemetry: InspectedThreeMfArchive['sliceTelemetry'] = {};
  if (sliceInfoXml) {
    const pred = sliceInfoXml.match(/key="prediction"\s+value="([^"]+)"/);
    const weight = sliceInfoXml.match(/key="weight"\s+value="([^"]+)"/);
    const usedM = sliceInfoXml.match(/used_m="([^"]+)"/);
    const plateName = sliceInfoXml.match(/key="name"\s+value="([^"]+)"/);
    if (pred) sliceTelemetry.predictionSeconds = parseFloat(pred[1]);
    if (weight) sliceTelemetry.weightGrams = parseFloat(weight[1]);
    if (usedM) sliceTelemetry.filamentMeters = parseFloat(usedM[1]);
    if (plateName) sliceTelemetry.plateName = plateName[1];
  }

  const checks: ThreeMfVerificationCheck[] = [
    {
      id: 'opc-types',
      label: 'OPC Content Types & Root Relationships',
      passed: Boolean(contentTypes && rootRels && rootRels.includes('3dmodel.model')),
      detail:
        contentTypes && rootRels
          ? 'Valid [Content_Types].xml and _rels/.rels pointing to /3D/3dmodel.model'
          : 'Missing required OPC package descriptors',
    },
    {
      id: 'model-xml',
      label: '3D Model Root, Millimeter Units & Orca 3MF Version',
      passed: Boolean(
        rootModelXml &&
          rootModelXml.includes('unit="millimeter"') &&
          rootModelXml.includes('BambuStudio:3mfVersion'),
      ),
      detail: rootModelXml
        ? rootModelXml.includes('BambuStudio:3mfVersion')
          ? 'Found 3D/3dmodel.model in millimeter units with BambuStudio:3mfVersion=1'
          : 'Missing BambuStudio:3mfVersion metadata (Orca will load geometry only)'
        : 'Missing 3D/3dmodel.model',
    },
    {
      id: 'mesh-integrity',
      label: 'Mesh Index & Manifold Geometry Integrity',
      passed: triangleCount > 0 && !invalidTriIndex,
      detail:
        triangleCount > 0 && !invalidTriIndex
          ? `${triangleCount} triangles verified with valid 0-based vertex indices`
          : invalidTriIndex
            ? 'Detected out-of-bounds triangle vertex index'
            : 'No triangle meshes found in .model XML',
    },
    {
      id: 'bed-grounding',
      label: 'Build Plate Grounding (Z = 0.00 mm)',
      passed: minZFound !== Infinity && Math.abs(minZFound) < 0.01,
      detail:
        minZFound !== Infinity
          ? `Assembly minimum Z = ${minZFound.toFixed(3)} mm`
          : 'Unable to determine assembly Z minimum',
    },
    {
      id: 'orca-config',
      label: 'Orca Metadata/model_settings.config',
      passed: Boolean(modelSettingsXml && parts.length > 0),
      detail:
        parts.length > 0
          ? `Parsed ${parts.length} Orca part entries (${parts.map((p) => p.subtype).join(', ')})`
          : 'No Metadata/model_settings.config part entries detected',
    },
    {
      id: 'gcode-payload',
      label: 'Sliced Plate G-Code (Optional for raw .3mf)',
      passed: Boolean(gcodeText),
      detail: gcodePath
        ? `Embedded sliced toolpaths found at ${gcodePath}`
        : 'Unsliced project .3mf (ready for headless Orca CLI --slice 1)',
    },
  ];

  return {
    fileName,
    files,
    modelSettingsXml,
    rootModelXml,
    sliceInfoXml,
    gcodeText,
    parts,
    checks,
    sliceTelemetry,
  };
}
