import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import {
  generateBookmarkletCode,
  generateOrcaPartConfigFeatureScript,
  INLINE_EVAL_FEATURESCRIPT,
  parseOnshapeTabUrl,
} from './featurescriptGenerator';
import {
  createDefaultDaemonConfig,
  generatePythonDaemonFiles,
} from './pythonDaemonGenerator';

test('generateOrcaPartConfigFeatureScript includes all 8 MVP keys and setAttribute call', () => {
  const fsCode = generateOrcaPartConfigFeatureScript({ fsVersion: 2543, highlightModifiers: true });
  assert.ok(fsCode.includes('FeatureScript 2543;'));
  assert.ok(fsCode.includes('"name" : "orca_config"'));
  assert.ok(fsCode.includes('setAttribute(context,'));

  const expectedKeys = [
    '"subtype"',
    '"wall_loops"',
    '"sparse_infill_density"',
    '"sparse_infill_pattern"',
    '"top_shell_layers"',
    '"bottom_shell_layers"',
    '"fuzzy_skin"',
    '"extruder"',
    '"enable_support"',
  ];
  for (const key of expectedKeys) {
    assert.ok(fsCode.includes(key), `FeatureScript missing key ${key}`);
  }
  assert.ok(INLINE_EVAL_FEATURESCRIPT.includes('body.transientId'));
});

test('parseOnshapeTabUrl extracts workspace, version, and configuration params accurately', () => {
  const validWorkspace = parseOnshapeTabUrl(
    'https://cad.onshape.com/documents/a1b2c3d4/w/e5f6g7h8/e/i9j0k1l2?configuration=Profile%3DPETG',
  );
  assert.equal(validWorkspace.valid, true);
  assert.equal(validWorkspace.did, 'a1b2c3d4');
  assert.equal(validWorkspace.wvm, 'w');
  assert.equal(validWorkspace.wvmid, 'e5f6g7h8');
  assert.equal(validWorkspace.eid, 'i9j0k1l2');
  assert.equal(validWorkspace.configuration, 'Profile=PETG');

  const validVersion = parseOnshapeTabUrl(
    'https://cad.onshape.com/documents/doc99/v/ver42/e/elem01',
  );
  assert.equal(validVersion.valid, true);
  assert.equal(validVersion.wvm, 'v');

  const invalid = parseOnshapeTabUrl('https://cad.onshape.com/documents');
  assert.equal(invalid.valid, false);
  assert.ok(invalid.error);
});

test('generateBookmarkletCode targets configured daemon port', () => {
  const bm = generateBookmarkletCode('http://127.0.0.1:9001/');
  assert.ok(bm.startsWith('javascript:'));
  assert.ok(bm.includes('http://127.0.0.1:9001/api/slice'));
  assert.ok(bm.includes('http://127.0.0.1:9001/viewer/'));
});

test('generatePythonDaemonFiles produces syntactically valid Python modules with PNA + CORS', () => {
  const cfg = createDefaultDaemonConfig('macos');
  const files = generatePythonDaemonFiles(cfg);

  const byPath = new Map(files.map((f) => [f.path, f]));
  assert.ok(byPath.has('orca_bridge/pyproject.toml'));
  assert.ok(byPath.has('orca_bridge/.python-version'));
  assert.ok(byPath.has('orca_bridge/app.py'));
  assert.ok(byPath.has('orca_bridge/onshape_client.py'));
  assert.ok(byPath.has('orca_bridge/threemf_compiler.py'));
  assert.ok(byPath.has('orca_bridge/orca_runner.py'));
  assert.ok(byPath.has('orca_bridge/probe_orca.py'));
  assert.ok(byPath.has('orca_bridge/bookmarklet.js'));
  assert.ok(byPath.has('orca_bridge/static/viewer.html'));
  assert.ok(byPath.has('orca_bridge/test_bridge.py'));

  // Validate pyproject.toml parses cleanly with Python 3.11 tomllib
  execFileSync(
    'python3',
    [
      '-c',
      'import sys, tomllib; d = tomllib.loads(sys.stdin.read()); assert d["project"]["name"] == "orca-bridge"; assert d["tool"]["uv"]["package"] is False',
    ],
    { input: byPath.get('orca_bridge/pyproject.toml')!.content, stdio: ['pipe', 'pipe', 'pipe'] },
  );

  const appCode = byPath.get('orca_bridge/app.py')!.content;
  assert.ok(appCode.includes('Access-Control-Allow-Private-Network'));
  assert.ok(appCode.includes('https://cad.onshape.com'));

  const runnerCode = byPath.get('orca_bridge/orca_runner.py')!.content;
  assert.ok(runnerCode.includes('--load-settings'));
  assert.ok(runnerCode.includes('--arrange'));
  assert.ok(runnerCode.includes('--slice'));
  assert.ok(runnerCode.includes('--export-3mf'));

  // Validate every generated Python module with real Python 3 AST parser
  const pyFiles = files.filter((f) => f.language === 'python');
  for (const py of pyFiles) {
    execFileSync('python3', ['-c', 'import ast, sys; ast.parse(sys.stdin.read())'], {
      input: py.content,
      stdio: ['pipe', 'pipe', 'pipe'],
    });
  }

  // Execute the generated zero-dependency unittest suite end-to-end in Python 3
  const verifyScript = `
import json, pathlib, subprocess, sys, tempfile
files = json.loads(sys.stdin.read())
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    for name, content in files.items():
        (root / name).write_text(content, encoding='utf-8')
    proc = subprocess.run(
        [sys.executable, '-m', 'unittest', 'test_bridge.py', '-v'],
        cwd=tmp,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + proc.stderr)
        sys.exit(proc.returncode)
    print(json.dumps({'ok': True, 'stderr_lines': len(proc.stderr.splitlines())}))
`;
  const pyMap: Record<string, string> = {};
  for (const py of pyFiles) {
    const baseName = py.path.split('/').pop()!;
    pyMap[baseName] = py.content;
  }
  const stdout = execFileSync('python3', ['-c', verifyScript], {
    input: JSON.stringify(pyMap),
    encoding: 'utf-8',
  });
  const parsed = JSON.parse(stdout.trim());
  assert.equal(parsed.ok, true);
});
