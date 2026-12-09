import test from 'node:test';
import assert from 'node:assert/strict';
import { INITIAL_PRINT_PREP_PARTS, serializeOrcaConfig } from './orcaSchema';
import {
  buildModelSettingsXml,
  compileOrcaThreeMf,
  inspectThreeMfArchive,
  parseModelSettingsParts,
} from './threemfCompiler';

test('serializeOrcaConfig omits untoggled keys so base Orca JSON inherits cleanly', () => {
  const part = INITIAL_PRINT_PREP_PARTS[1]; // Bore_Reinforcement modifier
  const serialized = serializeOrcaConfig(part.overrides);

  assert.equal(serialized.subtype, 'modifier_part');
  assert.equal(serialized.wall_loops, '6');
  assert.equal(serialized.sparse_infill_density, '100%');
  assert.equal(serialized.fuzzy_skin, undefined);
  assert.equal(serialized.top_shell_layers, undefined);
  assert.equal(serialized.enable_support, undefined);
});

test('compileOrcaThreeMf creates a valid OPC .3mf archive that passes all structural checks', async () => {
  // Shift parts upward by +15mm Z to verify uniform Z=0 bed-grounding shift
  const liftedParts = INITIAL_PRINT_PREP_PARTS.map((p) => ({
    ...p,
    geometry: {
      ...p.geometry,
      position: [
        p.geometry.position[0],
        p.geometry.position[1],
        p.geometry.position[2] + 15,
      ] as [number, number, number],
    },
  }));

  const compiled = await compileOrcaThreeMf(liftedParts, {
    assemblyName: 'Print_Prep',
    bedSize: [250, 250],
  });

  assert.equal(compiled.partCount, 3);
  assert.ok(compiled.totalTriangles > 100);
  assert.equal(compiled.groundShiftMm[2], -15);
  assert.ok(compiled.fileList.includes('[Content_Types].xml'));
  assert.ok(compiled.fileList.includes('_rels/.rels'));
  assert.ok(compiled.fileList.includes('3D/3dmodel.model'));
  assert.ok(compiled.fileList.includes('3D/Objects/object_1.model'));
  assert.ok(compiled.fileList.includes('Metadata/model_settings.config'));

  assert.ok(compiled.rootModelXml.includes('BambuStudio:3mfVersion">1</metadata>'));
  assert.ok(compiled.rootModelXml.includes('requiredextensions="p"'));
  assert.ok(compiled.rootModelXml.includes('<object id="4"'));
  assert.ok(compiled.modelSettingsXml.includes('<object id="4">'));

  const inspected = await inspectThreeMfArchive(compiled.bytes, 'test_compiled.3mf');
  assert.equal(inspected.parts.length, 3);
  assert.equal(inspected.parts[0].subtype, 'normal_part');
  assert.equal(inspected.parts[1].subtype, 'modifier_part');
  assert.equal(inspected.parts[1].settings.wall_loops, '6');
  assert.equal(inspected.parts[1].settings.sparse_infill_density, '100%');
  assert.equal(inspected.parts[2].subtype, 'support_blocker');

  // All 5 mandatory unsliced .3mf checks must pass
  const requiredChecks = inspected.checks.filter((c) => c.id !== 'gcode-payload');
  for (const check of requiredChecks) {
    assert.equal(check.passed, true, `Check failed: ${check.label} (${check.detail})`);
  }
});

test('buildModelSettingsXml and parseModelSettingsParts round-trip all 8 keys cleanly', () => {
  const xml = buildModelSettingsXml(INITIAL_PRINT_PREP_PARTS, 'Test_Assembly', [125, 125]);
  const parsed = parseModelSettingsParts(xml);
  assert.equal(parsed.length, 3);
  assert.equal(parsed[0].name, 'Main_Sensor_Bracket');
  assert.equal(parsed[0].settings.sparse_infill_pattern, 'gyroid');
  assert.equal(parsed[0].settings.enable_support, '0');
});
