import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatDuration,
  generateSampleOrcaGcode,
  parseOrcaGcode,
} from './gcodeParser';

test('parseOrcaGcode parses generated reference bracket with all Orca feature types', () => {
  const sample = generateSampleOrcaGcode({
    wallLoops: 4,
    modifierWallLoops: 6,
    infillDensityPct: 25,
    layerHeight: 0.4,
  });

  const parsed = parseOrcaGcode(sample);

  assert.equal(parsed.stats.totalLayers, 45);
  assert.equal(parsed.stats.estimatedTimeLabel, '42m 18s');
  assert.equal(parsed.stats.filamentWeightG, 20.9);
  assert.equal(parsed.stats.filamentLengthM, 6.84);
  assert.ok(parsed.segments.length > 500, 'Expected substantial toolpath segments');
  assert.ok(parsed.stats.featureLengthsMm.outer_wall > 0, 'Expected outer walls');
  assert.ok(parsed.stats.featureLengthsMm.inner_wall > 0, 'Expected inner walls');
  assert.ok(parsed.stats.featureLengthsMm.infill > 0, 'Expected sparse infill');
  assert.ok(parsed.stats.featureLengthsMm.bridge > 0, 'Expected bridge moves over nut cavity');
  assert.ok(parsed.stats.featureLengthsMm.overhang > 0, 'Expected overhang lip moves');
  assert.ok(parsed.stats.bridgeLayers >= 2, 'Expected bridge layers detected');
  assert.ok(parsed.stats.overhangLayers >= 2, 'Expected overhang layers detected');
});

test('parseOrcaGcode handles absolute extrusion (M82) and G92 resets accurately', () => {
  const gcode = [
    'M82',
    'G90',
    'G92 E0',
    ';LAYER_CHANGE',
    ';Z:0.2',
    ';TYPE:Outer wall',
    'G0 X10 Y10 F6000',
    'G1 X30 Y10 E1.2 F1800',
    'G1 X30 Y30 E2.4 F1800',
    'G92 E0',
    'G0 X10 Y10 F9000',
    'G1 X10 Y30 E1.2 F1800',
  ].join('\n');

  const parsed = parseOrcaGcode(gcode);
  assert.equal(parsed.stats.totalLayers, 1);
  assert.equal(parsed.stats.totalExtrusionMoves, 3);
  assert.equal(parsed.stats.totalTravelMoves, 2);
  assert.equal(Math.round(parsed.stats.featureLengthsMm.outer_wall), 60);
  assert.equal(parsed.bounds.minX, 10);
  assert.equal(parsed.bounds.maxX, 30);
});

test('formatDuration produces human-readable time labels', () => {
  assert.equal(formatDuration(45), '45s');
  assert.equal(formatDuration(2538), '42m 18s');
  assert.equal(formatDuration(7320), '2h 2m');
});
