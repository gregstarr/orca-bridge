export type OrcaPartSubtype =
  | 'normal_part'
  | 'modifier_part'
  | 'negative_part'
  | 'support_blocker'
  | 'support_enforcer';

export type OrcaInfillPattern =
  | 'gyroid'
  | 'grid'
  | 'cubic'
  | 'rectilinear'
  | 'alignedrectilinear'
  | 'triangles';

export type OrcaFuzzySkin = 'none' | 'outside' | 'all';

export interface OrcaOverrideField<T> {
  enabled: boolean;
  value: T;
}

export interface OrcaPartOverrides {
  subtype: OrcaPartSubtype;
  wall_loops: OrcaOverrideField<number>;
  sparse_infill_density: OrcaOverrideField<number>; // stored as integer 0..100, serialized as "25%"
  sparse_infill_pattern: OrcaOverrideField<OrcaInfillPattern>;
  top_shell_layers: OrcaOverrideField<number>;
  bottom_shell_layers: OrcaOverrideField<number>;
  fuzzy_skin: OrcaOverrideField<OrcaFuzzySkin>;
  extruder: OrcaOverrideField<number>;
  enable_support: OrcaOverrideField<boolean>;
}

export type PartGeometryKind = 'bracket' | 'cylinder' | 'box';

export interface PartGeometrySpec {
  kind: PartGeometryKind;
  /** Dimensions in mm: [widthX, depthY, heightZ] */
  size: [number, number, number];
  /** Center offset in Onshape Part Studio coordinates (mm) */
  position: [number, number, number];
}

export interface PrintPrepPart {
  id: string;
  transientId: string;
  name: string;
  description: string;
  geometry: PartGeometrySpec;
  overrides: OrcaPartOverrides;
}

export interface SerializedOrcaConfig {
  subtype: OrcaPartSubtype;
  wall_loops?: string;
  sparse_infill_density?: string;
  sparse_infill_pattern?: OrcaInfillPattern;
  top_shell_layers?: string;
  bottom_shell_layers?: string;
  fuzzy_skin?: OrcaFuzzySkin;
  extruder?: string;
  enable_support?: '0' | '1';
}

export const ORCA_SUBTYPE_OPTIONS: { value: OrcaPartSubtype; label: string; summary: string }[] = [
  { value: 'normal_part', label: 'Normal Part', summary: 'Printable solid body' },
  { value: 'modifier_part', label: 'Modifier Volume', summary: 'Overrides settings inside overlap' },
  { value: 'negative_part', label: 'Negative Volume', summary: 'Boolean cutout during slicing' },
  { value: 'support_blocker', label: 'Support Blocker', summary: 'Prevents auto-generated supports' },
  { value: 'support_enforcer', label: 'Support Enforcer', summary: 'Forces supports on enclosed faces' },
];

export const ORCA_INFILL_PATTERNS: OrcaInfillPattern[] = [
  'gyroid',
  'grid',
  'cubic',
  'rectilinear',
  'alignedrectilinear',
  'triangles',
];

export const ORCA_FUZZY_SKIN_OPTIONS: OrcaFuzzySkin[] = ['none', 'outside', 'all'];

export function serializeOrcaConfig(overrides: OrcaPartOverrides): SerializedOrcaConfig {
  const config: SerializedOrcaConfig = {
    subtype: overrides.subtype,
  };

  if (overrides.wall_loops.enabled) {
    config.wall_loops = String(Math.max(1, Math.min(20, Math.round(overrides.wall_loops.value))));
  }
  if (overrides.sparse_infill_density.enabled) {
    const pct = Math.max(0, Math.min(100, Math.round(overrides.sparse_infill_density.value)));
    config.sparse_infill_density = `${pct}%`;
  }
  if (overrides.sparse_infill_pattern.enabled) {
    config.sparse_infill_pattern = overrides.sparse_infill_pattern.value;
  }
  if (overrides.top_shell_layers.enabled) {
    config.top_shell_layers = String(
      Math.max(0, Math.min(20, Math.round(overrides.top_shell_layers.value))),
    );
  }
  if (overrides.bottom_shell_layers.enabled) {
    config.bottom_shell_layers = String(
      Math.max(0, Math.min(20, Math.round(overrides.bottom_shell_layers.value))),
    );
  }
  if (overrides.fuzzy_skin.enabled) {
    config.fuzzy_skin = overrides.fuzzy_skin.value;
  }
  if (overrides.extruder.enabled) {
    config.extruder = String(Math.max(1, Math.min(16, Math.round(overrides.extruder.value))));
  }
  if (overrides.enable_support.enabled) {
    config.enable_support = overrides.enable_support.value ? '1' : '0';
  }

  return config;
}

export function countActiveOverrides(overrides: OrcaPartOverrides): number {
  let count = 0;
  if (overrides.wall_loops.enabled) count++;
  if (overrides.sparse_infill_density.enabled) count++;
  if (overrides.sparse_infill_pattern.enabled) count++;
  if (overrides.top_shell_layers.enabled) count++;
  if (overrides.bottom_shell_layers.enabled) count++;
  if (overrides.fuzzy_skin.enabled) count++;
  if (overrides.extruder.enabled) count++;
  if (overrides.enable_support.enabled) count++;
  return count;
}

export const INITIAL_PRINT_PREP_PARTS: PrintPrepPart[] = [
  {
    id: 'part-1',
    transientId: 'JHD',
    name: 'Main_Sensor_Bracket',
    description: 'Primary structural housing with M4 flange and bridged cable channel',
    geometry: {
      kind: 'bracket',
      size: [68, 44, 18],
      position: [0, 0, 9],
    },
    overrides: {
      subtype: 'normal_part',
      wall_loops: { enabled: true, value: 4 },
      sparse_infill_density: { enabled: true, value: 25 },
      sparse_infill_pattern: { enabled: true, value: 'gyroid' },
      top_shell_layers: { enabled: false, value: 5 },
      bottom_shell_layers: { enabled: false, value: 4 },
      fuzzy_skin: { enabled: false, value: 'none' },
      extruder: { enabled: true, value: 1 },
      enable_support: { enabled: true, value: false },
    },
  },
  {
    id: 'part-2',
    transientId: 'JHF',
    name: 'Bore_Reinforcement',
    description: 'Overlapping cylindrical modifier around heat-set M4 insert boss',
    geometry: {
      kind: 'cylinder',
      size: [18, 18, 16],
      position: [18, 0, 8],
    },
    overrides: {
      subtype: 'modifier_part',
      wall_loops: { enabled: true, value: 6 },
      sparse_infill_density: { enabled: true, value: 100 },
      sparse_infill_pattern: { enabled: false, value: 'rectilinear' },
      top_shell_layers: { enabled: false, value: 5 },
      bottom_shell_layers: { enabled: false, value: 4 },
      fuzzy_skin: { enabled: false, value: 'none' },
      extruder: { enabled: false, value: 1 },
      enable_support: { enabled: false, value: false },
    },
  },
  {
    id: 'part-3',
    transientId: 'JHH',
    name: 'Bridge_Cavity_Blocker',
    description: 'Blocks auto-supports inside self-bridged nut pocket',
    geometry: {
      kind: 'box',
      size: [20, 14, 7],
      position: [-16, 0, 4.5],
    },
    overrides: {
      subtype: 'support_blocker',
      wall_loops: { enabled: false, value: 2 },
      sparse_infill_density: { enabled: false, value: 15 },
      sparse_infill_pattern: { enabled: false, value: 'gyroid' },
      top_shell_layers: { enabled: false, value: 4 },
      bottom_shell_layers: { enabled: false, value: 4 },
      fuzzy_skin: { enabled: false, value: 'none' },
      extruder: { enabled: false, value: 1 },
      enable_support: { enabled: false, value: false },
    },
  },
];
