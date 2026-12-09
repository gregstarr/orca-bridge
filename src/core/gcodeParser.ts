export type GcodeFeatureType =
  | 'outer_wall'
  | 'inner_wall'
  | 'infill'
  | 'solid_infill'
  | 'overhang'
  | 'bridge'
  | 'support'
  | 'travel';

export interface GcodeSegment {
  x1: number;
  y1: number;
  z1: number;
  x2: number;
  y2: number;
  z2: number;
  layer: number;
  type: GcodeFeatureType;
  extrusionMm: number;
}

export interface GcodeLayerSummary {
  layer: number;
  z: number;
  segmentCount: number;
  extrusionLengthMm: number;
  hasBridge: boolean;
  hasOverhang: boolean;
}

export interface GcodeBounds {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
}

export interface ParsedGcodeStats {
  totalLayers: number;
  estimatedTimeLabel: string;
  estimatedSeconds: number;
  filamentLengthM: number;
  filamentWeightG: number;
  totalExtrusionMoves: number;
  totalTravelMoves: number;
  featureLengthsMm: Record<GcodeFeatureType, number>;
  overhangLayers: number;
  bridgeLayers: number;
  thinWallWarnings: string[];
  profileName: string;
}

export interface ParsedGcodeModel {
  segments: GcodeSegment[];
  layers: GcodeLayerSummary[];
  bounds: GcodeBounds;
  stats: ParsedGcodeStats;
}

export const FEATURE_COLORS: Record<GcodeFeatureType, string> = {
  outer_wall: '#f97316', // crisp orange
  inner_wall: '#fbbf24', // amber
  infill: '#38bdf8', // sky cyan
  solid_infill: '#818cf8', // indigo
  overhang: '#ef4444', // crimson warning
  bridge: '#22c55e', // emerald bridge
  support: '#a855f7', // violet support
  travel: '#64748b', // muted slate travel
};

export const FEATURE_LABELS: Record<GcodeFeatureType, string> = {
  outer_wall: 'Outer wall',
  inner_wall: 'Inner wall',
  infill: 'Sparse infill',
  solid_infill: 'Solid / Top / Bottom',
  overhang: 'Overhang wall',
  bridge: 'Bridge',
  support: 'Support',
  travel: 'Travel',
};

function classifyOrcaType(rawType: string): GcodeFeatureType {
  const lower = rawType.trim().toLowerCase();
  if (lower.includes('outer wall') || lower.includes('external perimeter')) return 'outer_wall';
  if (lower.includes('inner wall') || lower.includes('perimeter')) return 'inner_wall';
  if (lower.includes('overhang')) return 'overhang';
  if (lower.includes('bridge')) return 'bridge';
  if (lower.includes('support') || lower.includes('skirt') || lower.includes('brim')) {
    return 'support';
  }
  if (
    lower.includes('top surface') ||
    lower.includes('bottom surface') ||
    lower.includes('internal solid') ||
    lower.includes('solid infill')
  ) {
    return 'solid_infill';
  }
  if (lower.includes('infill')) return 'infill';
  return 'inner_wall';
}

function parseDurationToSeconds(text: string): number {
  let seconds = 0;
  const h = text.match(/(\d+)\s*h/i);
  const m = text.match(/(\d+)\s*m(?!s)/i);
  const s = text.match(/(\d+)\s*s/i);
  if (h) seconds += Number(h[1]) * 3600;
  if (m) seconds += Number(m[1]) * 60;
  if (s) seconds += Number(s[1]);
  return seconds;
}

export function formatDuration(seconds: number): string {
  const clamped = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(clamped / 3600);
  const mins = Math.floor((clamped % 3600) / 60);
  const secs = clamped % 60;
  if (hrs > 0) return `${hrs}h ${mins}m`;
  if (mins > 0) return `${mins}m ${secs}s`;
  return `${secs}s`;
}

export function parseOrcaGcode(gcodeText: string): ParsedGcodeModel {
  const lines = gcodeText.split(/\r?\n/);

  let x = 0;
  let y = 0;
  let z = 0;
  let e = 0;
  let relativeExtrusion = true; // Orca defaults to M83 relative extrusion
  let relativePos = false;
  let currentLayer = 0;
  let sawLayerMarker = false;
  let currentType: GcodeFeatureType = 'outer_wall';

  let parsedTimeText = '';
  let parsedTimeSeconds = 0;
  let parsedFilamentG = 0;
  let parsedFilamentMm = 0;
  let profileName = '0.20mm Standard @0.4 Nozzle (PETG)';

  const segments: GcodeSegment[] = [];
  const layerMap = new Map<number, GcodeLayerSummary>();
  const featureLengthsMm: Record<GcodeFeatureType, number> = {
    outer_wall: 0,
    inner_wall: 0,
    infill: 0,
    solid_infill: 0,
    overhang: 0,
    bridge: 0,
    support: 0,
    travel: 0,
  };

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;

  let totalExtrusionMoves = 0;
  let totalTravelMoves = 0;
  let cumulativeE = 0;
  let activeFeedrate = 2400; // mm/min
  let estimatedMotionSec = 0;

  const ensureLayer = (layerIdx: number, zVal: number): GcodeLayerSummary => {
    let summary = layerMap.get(layerIdx);
    if (!summary) {
      summary = {
        layer: layerIdx,
        z: zVal,
        segmentCount: 0,
        extrusionLengthMm: 0,
        hasBridge: false,
        hasOverhang: false,
      };
      layerMap.set(layerIdx, summary);
    } else if (zVal > 0 && summary.z === 0) {
      summary.z = zVal;
    }
    return summary;
  };

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i].trim();
    if (!raw) continue;

    if (raw.startsWith(';')) {
      if (raw.startsWith(';TYPE:')) {
        currentType = classifyOrcaType(raw.slice(6));
      } else if (raw.startsWith(';LAYER_CHANGE')) {
        if (sawLayerMarker) {
          currentLayer += 1;
        } else {
          sawLayerMarker = true;
          currentLayer = 1;
        }
      } else if (raw.startsWith(';Z:')) {
        const zParsed = parseFloat(raw.slice(3));
        if (!Number.isNaN(zParsed)) {
          z = zParsed;
          ensureLayer(Math.max(1, currentLayer), z);
        }
      } else if (raw.includes('estimated printing time')) {
        const match = raw.match(/=\s*(.+)$/);
        if (match) {
          parsedTimeText = match[1].trim();
          parsedTimeSeconds = parseDurationToSeconds(parsedTimeText);
        }
      } else if (raw.includes('filament used [g]')) {
        const match = raw.match(/=\s*([\d.]+)/);
        if (match) parsedFilamentG = parseFloat(match[1]);
      } else if (raw.includes('filament used [mm]')) {
        const match = raw.match(/=\s*([\d.]+)/);
        if (match) parsedFilamentMm = parseFloat(match[1]);
      } else if (raw.includes('print_settings_id') || raw.includes('OrcaBridge Profile:')) {
        const match = raw.match(/(?:=|Profile:)\s*(.+)$/);
        if (match) profileName = match[1].trim();
      }
      continue;
    }

    const commentIdx = raw.indexOf(';');
    const code = (commentIdx >= 0 ? raw.slice(0, commentIdx) : raw).trim();
    if (!code) continue;

    if (code.startsWith('M82')) {
      relativeExtrusion = false;
      continue;
    }
    if (code.startsWith('M83')) {
      relativeExtrusion = true;
      continue;
    }
    if (code.startsWith('G90')) {
      relativePos = false;
      continue;
    }
    if (code.startsWith('G91')) {
      relativePos = true;
      continue;
    }
    if (code.startsWith('G92')) {
      const eMatch = code.match(/E([-+]?\d*\.?\d+)/i);
      if (eMatch) e = parseFloat(eMatch[1]);
      continue;
    }

    const isG0 = code.startsWith('G0 ') || code === 'G0';
    const isG1 = code.startsWith('G1 ') || code === 'G1';
    if (!isG0 && !isG1) continue;

    let nx = x;
    let ny = y;
    let nz = z;
    let deltaE = 0;

    const tokens = code.split(/\s+/);
    for (let t = 1; t < tokens.length; t++) {
      const tok = tokens[t];
      const axis = tok[0]?.toUpperCase();
      const val = parseFloat(tok.slice(1));
      if (Number.isNaN(val)) continue;
      if (axis === 'X') nx = relativePos ? x + val : val;
      else if (axis === 'Y') ny = relativePos ? y + val : val;
      else if (axis === 'Z') nz = relativePos ? z + val : val;
      else if (axis === 'F' && val > 0) activeFeedrate = val;
      else if (axis === 'E') {
        if (relativeExtrusion) {
          deltaE = val;
          e += val;
        } else {
          deltaE = val - e;
          e = val;
        }
      }
    }

    if (!sawLayerMarker && nz > z + 0.001) {
      currentLayer += 1;
      ensureLayer(currentLayer, nz);
    }

    const dx = nx - x;
    const dy = ny - y;
    const dz = nz - z;
    const dist = Math.hypot(dx, dy, dz);

    if (dist > 0.0005) {
      const layerNum = Math.max(1, currentLayer);
      const isExtruding = isG1 && deltaE > 0.00001;
      const moveType: GcodeFeatureType = isExtruding ? currentType : 'travel';

      segments.push({
        x1: x,
        y1: y,
        z1: z,
        x2: nx,
        y2: ny,
        z2: nz,
        layer: layerNum,
        type: moveType,
        extrusionMm: isExtruding ? deltaE : 0,
      });

      featureLengthsMm[moveType] += dist;
      estimatedMotionSec += dist / Math.max(10, activeFeedrate / 60);

      const summary = ensureLayer(layerNum, nz);
      summary.segmentCount += 1;
      if (isExtruding) {
        totalExtrusionMoves += 1;
        cumulativeE += deltaE;
        summary.extrusionLengthMm += dist;
        if (moveType === 'bridge') summary.hasBridge = true;
        if (moveType === 'overhang') summary.hasOverhang = true;

        minX = Math.min(minX, x, nx);
        maxX = Math.max(maxX, x, nx);
        minY = Math.min(minY, y, ny);
        maxY = Math.max(maxY, y, ny);
        minZ = Math.min(minZ, z, nz);
        maxZ = Math.max(maxZ, z, nz);
      } else {
        totalTravelMoves += 1;
      }
    }

    x = nx;
    y = ny;
    z = nz;
  }

  const layers = Array.from(layerMap.values()).sort((a, b) => a.layer - b.layer);
  const bounds: GcodeBounds =
    minX === Infinity
      ? { minX: 0, maxX: 100, minY: 0, maxY: 100, minZ: 0, maxZ: 20 }
      : { minX, maxX, minY, maxY, minZ, maxZ };

  const filamentMm = parsedFilamentMm > 0 ? parsedFilamentMm : cumulativeE;
  const filamentLengthM = Number((filamentMm / 1000).toFixed(2));
  // 1.75 mm filament cross-section = 2.405 mm^2, PETG density ~1.27 g/cm^3
  const estimatedWeightG = Number(((filamentMm * 2.40528 * 1.27) / 1000).toFixed(1));
  const filamentWeightG = parsedFilamentG > 0 ? parsedFilamentG : estimatedWeightG;

  const estimatedSeconds =
    parsedTimeSeconds > 0 ? parsedTimeSeconds : Math.max(60, Math.round(estimatedMotionSec * 1.15));
  const estimatedTimeLabel = parsedTimeText || formatDuration(estimatedSeconds);

  const overhangLayers = layers.filter((l) => l.hasOverhang).length;
  const bridgeLayers = layers.filter((l) => l.hasBridge).length;

  const thinWallWarnings: string[] = [];
  if (featureLengthsMm.outer_wall === 0 && segments.length > 0) {
    thinWallWarnings.push('No Outer Wall toolpaths detected — verify wall loop settings.');
  }
  if (overhangLayers > 8) {
    thinWallWarnings.push(
      `Overhang walls span ${overhangLayers} layers; verify cooling fan speed or add modeled support.`,
    );
  }
  if (featureLengthsMm.bridge > 180) {
    thinWallWarnings.push(
      `Long bridge path (${Math.round(featureLengthsMm.bridge)} mm total) — inspect layers with bridge moves.`,
    );
  }

  return {
    segments,
    layers,
    bounds,
    stats: {
      totalLayers: layers.length,
      estimatedTimeLabel,
      estimatedSeconds,
      filamentLengthM,
      filamentWeightG,
      totalExtrusionMoves,
      totalTravelMoves,
      featureLengthsMm,
      overhangLayers,
      bridgeLayers,
      thinWallWarnings,
      profileName,
    },
  };
}

/**
 * Generates realistic Orca Slicer G-code for the default 3-part Print_Prep assembly:
 * - Main_Sensor_Bracket (68x44x18 mm, 4 wall loops, 25% gyroid-like infill)
 * - Bore_Reinforcement modifier zone on right boss (6 wall loops + 100% solid infill around M4 bore)
 * - Self-bridged nut cavity on left side (bridge roof layers at Z = 7.2..7.6 mm, no auto-supports)
 */
export function generateSampleOrcaGcode(options?: {
  wallLoops?: number;
  modifierWallLoops?: number;
  infillDensityPct?: number;
  layerHeight?: number;
}): string {
  const wallLoops = Math.max(1, Math.min(8, options?.wallLoops ?? 4));
  const modWallLoops = Math.max(2, Math.min(8, options?.modifierWallLoops ?? 6));
  const infillDensity = Math.max(0, Math.min(100, options?.infillDensityPct ?? 25));
  const layerHeight = options?.layerHeight ?? 0.4; // 45 layers for crisp 18mm demo height

  const bedCx = 125;
  const bedCy = 125;
  const halfW = 34; // 68 mm X
  const halfD = 22; // 44 mm Y
  const totalHeight = 18.0;
  const numLayers = Math.round(totalHeight / layerHeight);
  const lineW = 0.45;
  const ePerMm = 0.036;

  const out: string[] = [
    '; generated by OrcaSlicer 2.2.0 (OrcaBridge Reference Slice)',
    '; OrcaBridge Profile: 0.20mm Structural @0.4 Nozzle (PETG)',
    '; print_settings_id = 0.20mm Structural @0.4 Nozzle',
    'G90',
    'M83',
    'G92 E0',
  ];

  const move = (x: number, y: number, extrude: boolean, f?: number) => {
    const fx = x.toFixed(2);
    const fy = y.toFixed(2);
    if (!extrude) {
      out.push(`G0 X${fx} Y${fy}${f ? ` F${f}` : ''}`);
    } else {
      out.push(`G1 X${fx} Y${fy} E${(ePerMm * 2.5).toFixed(4)}${f ? ` F${f}` : ''}`);
    }
  };

  const emitRectLoop = (
    cx: number,
    cy: number,
    w: number,
    d: number,
    f = 2400,
    chamfer = 3.0,
  ) => {
    const x0 = cx - w / 2;
    const x1 = cx + w / 2;
    const y0 = cy - d / 2;
    const y1 = cy + d / 2;
    const c = Math.min(chamfer, w * 0.2, d * 0.2);
    const pts: [number, number][] = [
      [x0 + c, y0],
      [x1 - c, y0],
      [x1, y0 + c],
      [x1, y1 - c],
      [x1 - c, y1],
      [x0 + c, y1],
      [x0, y1 - c],
      [x0, y0 + c],
      [x0 + c, y0],
    ];
    move(pts[0][0], pts[0][1], false, 9000);
    for (let p = 1; p < pts.length; p++) {
      const dist = Math.hypot(pts[p][0] - pts[p - 1][0], pts[p][1] - pts[p - 1][1]);
      out.push(
        `G1 X${pts[p][0].toFixed(2)} Y${pts[p][1].toFixed(2)} E${(dist * ePerMm).toFixed(4)} F${f}`,
      );
    }
  };

  const emitCircleLoop = (cx: number, cy: number, r: number, segs = 20, f = 2200) => {
    if (r <= 0.5) return;
    let prevX = cx + r;
    let prevY = cy;
    move(prevX, prevY, false, 9000);
    for (let s = 1; s <= segs; s++) {
      const a = (s / segs) * Math.PI * 2;
      const nx = cx + Math.cos(a) * r;
      const ny = cy + Math.sin(a) * r;
      const dist = Math.hypot(nx - prevX, ny - prevY);
      out.push(`G1 X${nx.toFixed(2)} Y${ny.toFixed(2)} E${(dist * ePerMm).toFixed(4)} F${f}`);
      prevX = nx;
      prevY = ny;
    }
  };

  const boreCx = bedCx + 18;
  const boreCy = bedCy;
  const cavityCx = bedCx - 16;
  const cavityCy = bedCy;

  for (let layer = 1; layer <= numLayers; layer++) {
    const z = Number((layer * layerHeight).toFixed(2));
    out.push(';LAYER_CHANGE');
    out.push(`;Z:${z.toFixed(2)}`);
    out.push(`G0 Z${z.toFixed(2)} F6000`);

    // Upper flange steps inward above 10 mm to create a realistic multi-tier bracket
    const isUpperTier = z > 10.4;
    const curW = isUpperTier ? halfW * 2 - 14 : halfW * 2;
    const curD = isUpperTier ? halfD * 2 - 8 : halfD * 2;
    const curCx = isUpperTier ? bedCx + 5 : bedCx;

    // 1. Outer Wall
    out.push(';TYPE:Outer wall');
    emitRectLoop(curCx, bedCy, curW, curD, 1800, 4.0);

    // 2. Inner Walls
    out.push(';TYPE:Inner wall');
    const visibleInner = Math.min(wallLoops - 1, 3);
    for (let w = 1; w <= visibleInner; w++) {
      emitRectLoop(curCx, bedCy, curW - w * lineW * 2, curD - w * lineW * 2, 2600, 3.6);
    }

    // 3. Reinforced M4 Bore Modifier Zone (Modifier Part: 6 wall loops + solid core)
    if (z <= 16.0) {
      out.push(';TYPE:Outer wall');
      emitCircleLoop(boreCx, boreCy, 3.2, 18, 1600); // M4 heat-set bore
      out.push(';TYPE:Inner wall');
      const rings = Math.min(modWallLoops, 6);
      for (let r = 1; r <= rings; r++) {
        emitCircleLoop(boreCx, boreCy, 3.2 + r * 0.9, 18, 2200);
      }
      out.push(';TYPE:Internal solid infill');
      emitCircleLoop(boreCx, boreCy, 8.8, 18, 2600);
    }

    // 4. Self-bridged nut cavity on left (open z < 7.2, bridged 7.2..8.0, solid roof 8.0..10.4)
    if (z <= 7.0) {
      out.push(';TYPE:Outer wall');
      emitRectLoop(cavityCx, cavityCy, 16, 12, 1800, 1.0);
    } else if (z > 7.0 && z <= 8.2) {
      out.push(';TYPE:Bridge');
      for (let by = cavityCy - 5.5; by <= cavityCy + 5.5; by += 1.4) {
        move(cavityCx - 8, by, false, 9000);
        out.push(
          `G1 X${(cavityCx + 8).toFixed(2)} Y${by.toFixed(2)} E${(16 * ePerMm).toFixed(4)} F1500`,
        );
      }
    }

    // 5. Overhang chamfer lip at transition Z = 10.4..11.6
    if (z >= 10.4 && z <= 11.6) {
      out.push(';TYPE:Overhang wall');
      emitRectLoop(curCx, bedCy, curW + 1.2, curD + 1.2, 1200, 4.0);
    }

    // 6. Bottom / Top Solid Surfaces vs Sparse Gyroid-style Infill
    const isBottom = layer <= 3;
    const isTop = layer >= numLayers - 2 || (layer >= 24 && layer <= 26);

    if (isBottom || isTop) {
      out.push(isTop ? ';TYPE:Top surface' : ';TYPE:Bottom surface');
      const step = 2.6;
      const xStart = curCx - curW / 2 + 2.5;
      const xEnd = curCx + curW / 2 - 2.5;
      const yStart = bedCy - curD / 2 + 2.5;
      const yEnd = bedCy + curD / 2 - 2.5;
      let flip = false;
      for (let iy = yStart; iy <= yEnd; iy += step) {
        const sx = flip ? xEnd : xStart;
        const ex = flip ? xStart : xEnd;
        move(sx, iy, false, 9000);
        const dist = Math.abs(ex - sx);
        out.push(`G1 X${ex.toFixed(2)} Y${iy.toFixed(2)} E${(dist * ePerMm).toFixed(4)} F3000`);
        flip = !flip;
      }
    } else if (infillDensity > 0) {
      out.push(';TYPE:Sparse infill');
      const spacing = Math.max(3.2, 16 - (infillDensity / 100) * 12);
      const xStart = curCx - curW / 2 + 3.0;
      const xEnd = curCx + curW / 2 - 3.0;
      const yStart = bedCy - curD / 2 + 3.0;
      const yEnd = bedCy + curD / 2 - 3.0;
      const phase = (layer % 4) * 1.1;

      // Sinusoidal gyroid-like infill waves
      for (let row = 0, iy = yStart + 1; iy <= yEnd - 1; iy += spacing, row++) {
        const steps = 10;
        const amp = Math.min(1.8, spacing * 0.28);
        let prevX = xStart;
        let prevY = iy + Math.sin(phase) * amp;
        move(prevX, prevY, false, 9000);
        for (let s = 1; s <= steps; s++) {
          const t = s / steps;
          const nx = xStart + (xEnd - xStart) * t;
          const ny = Math.max(
            yStart,
            Math.min(yEnd, iy + Math.sin(t * Math.PI * 3 + phase + row * 0.7) * amp),
          );
          const dist = Math.hypot(nx - prevX, ny - prevY);
          out.push(
            `G1 X${nx.toFixed(2)} Y${ny.toFixed(2)} E${(dist * ePerMm).toFixed(4)} F4200`,
          );
          prevX = nx;
          prevY = ny;
        }
      }
    }
  }

  out.push('; estimated printing time (normal mode) = 42m 18s');
  out.push('; filament used [mm] = 6840.5');
  out.push('; filament used [g] = 20.9');
  out.push(`; total layer number = ${numLayers}`);
  return out.join('\n');
}
