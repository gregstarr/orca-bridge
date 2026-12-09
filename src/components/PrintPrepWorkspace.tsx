import { ChangeEvent, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Copy,
  Check,
  Download,
  Plus,
  Trash2,
  Upload,
  XCircle,
  Play,
} from 'lucide-react';
import {
  countActiveOverrides,
  ORCA_FUZZY_SKIN_OPTIONS,
  ORCA_INFILL_PATTERNS,
  ORCA_SUBTYPE_OPTIONS,
  OrcaFuzzySkin,
  OrcaInfillPattern,
  OrcaPartOverrides,
  OrcaPartSubtype,
  PrintPrepPart,
  serializeOrcaConfig,
} from '../core/orcaSchema';
import {
  buildModelSettingsXml,
  compileOrcaThreeMf,
  InspectedThreeMfArchive,
  inspectThreeMfArchive,
} from '../core/threemfCompiler';

interface PrintPrepWorkspaceProps {
  parts: PrintPrepPart[];
  bedWidthMm: number;
  bedDepthMm: number;
  onUpdatePart: (id: string, updater: (prev: PrintPrepPart) => PrintPrepPart) => void;
  onAddPart: () => void;
  onDeletePart: (id: string) => void;
  onLoadGcodeToViewer: (gcode: string, label: string) => void;
}

type RightTab = 'xml' | 'json' | 'verify';

export function PrintPrepWorkspace({
  parts,
  bedWidthMm,
  bedDepthMm,
  onUpdatePart,
  onAddPart,
  onDeletePart,
  onLoadGcodeToViewer,
}: PrintPrepWorkspaceProps) {
  const [selectedId, setSelectedId] = useState<string>(parts[0]?.id ?? '');
  const [rightTab, setRightTab] = useState<RightTab>('verify');
  const [copied, setCopied] = useState(false);
  const [verifying, setVerifying] = useState(false);
  const [inspection, setInspection] = useState<InspectedThreeMfArchive | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const uploadRef = useRef<HTMLInputElement | null>(null);

  const activePart = parts.find((p) => p.id === selectedId) ?? parts[0];

  const liveXml = useMemo(
    () => buildModelSettingsXml(parts, 'Print_Prep', [bedWidthMm / 2, bedDepthMm / 2]),
    [parts, bedWidthMm, bedDepthMm],
  );

  const liveReadbackJson = useMemo(() => {
    const map: Record<string, ReturnType<typeof serializeOrcaConfig>> = {};
    for (const part of parts) {
      map[part.transientId] = serializeOrcaConfig(part.overrides);
    }
    return JSON.stringify(map, null, 2);
  }, [parts]);

  const updateOverride = <K extends keyof OrcaPartOverrides>(
    key: K,
    value: OrcaPartOverrides[K],
  ) => {
    if (!activePart) return;
    onUpdatePart(activePart.id, (prev) => ({
      ...prev,
      overrides: {
        ...prev.overrides,
        [key]: value,
      },
    }));
  };

  const handleCopy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Clipboard blocked in some contexts
    }
  };

  const handleCompileAndVerify = async () => {
    setVerifying(true);
    setInspectError(null);
    try {
      const compiled = await compileOrcaThreeMf(parts, {
        assemblyName: 'Print_Prep',
        bedSize: [bedWidthMm, bedDepthMm],
      });
      const result = await inspectThreeMfArchive(compiled.bytes, 'compiled_Print_Prep.3mf');
      setInspection(result);
      setRightTab('verify');
    } catch (err) {
      setInspectError(err instanceof Error ? err.message : 'Failed to compile .3mf archive.');
    } finally {
      setVerifying(false);
    }
  };

  const handleDownloadTest3mf = async () => {
    setVerifying(true);
    setInspectError(null);
    try {
      const compiled = await compileOrcaThreeMf(parts, {
        assemblyName: 'Print_Prep',
        bedSize: [bedWidthMm, bedDepthMm],
      });
      const result = await inspectThreeMfArchive(compiled.bytes, 'compiled_Print_Prep.3mf');
      setInspection(result);

      const url = URL.createObjectURL(compiled.blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'compiled_Print_Prep.3mf';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setInspectError(err instanceof Error ? err.message : 'Failed to export .3mf archive.');
    } finally {
      setVerifying(false);
    }
  };

  const handleUpload3mf = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setVerifying(true);
    setInspectError(null);
    try {
      const buf = await file.arrayBuffer();
      const result = await inspectThreeMfArchive(buf, file.name);
      setInspection(result);
      setRightTab('verify');
    } catch (err) {
      setInspectError(
        err instanceof Error ? err.message : 'Unable to unzip or inspect uploaded .3mf file.',
      );
    } finally {
      setVerifying(false);
      if (uploadRef.current) uploadRef.current.value = '';
    }
  };

  return (
    <div className="mx-auto flex w-full max-w-[1400px] flex-1 flex-col gap-6 px-6 py-6">
      {/* Section Header */}
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900">
            Print Prep Studio &amp; .3mf Compiler
          </h1>
          <p className="mt-1 max-w-2xl text-sm text-slate-600">
            Configure the 8-key <code className="text-xs font-medium text-slate-800">orca_config</code>{' '}
            overrides per solid body, verify the generated Orca OPC package, or upload a ground-truth{' '}
            <code className="text-xs font-medium text-slate-800">.3mf</code> from your local Orca Slicer
            to diff its XML schema.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={uploadRef}
            type="file"
            accept=".3mf"
            onChange={handleUpload3mf}
            id="inspect-3mf-upload"
            className="sr-only"
          />
          <label
            htmlFor="inspect-3mf-upload"
            className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-800 transition-colors hover:bg-slate-50 whitespace-nowrap"
          >
            <Upload className="h-3.5 w-3.5" />
            Inspect Local .3mf
          </label>
          <button
            type="button"
            onClick={handleCompileAndVerify}
            disabled={verifying || parts.length === 0}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-800 transition-colors hover:bg-slate-50 disabled:opacity-50 whitespace-nowrap"
          >
            <Play className="h-3.5 w-3.5 text-orange-600" />
            Run .3mf Verification
          </button>
          <button
            type="button"
            onClick={handleDownloadTest3mf}
            disabled={verifying || parts.length === 0}
            className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white transition-colors hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
          >
            <Download className="h-3.5 w-3.5" />
            Download Test .3mf
          </button>
        </div>
      </div>

      {/* Main 2-Column Split */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left: Part List + 8-Key Inspector */}
        <div className="flex flex-col gap-6 lg:col-span-6">
          {/* Part Studio Body List */}
          <div className="rounded-xl border border-slate-200 bg-white">
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">Print_Prep Solid Bodies</h2>
                <p className="text-xs text-slate-500">
                  {parts.length} {parts.length === 1 ? 'body' : 'bodies'} locked to a single multi-part
                  Orca object
                </p>
              </div>
              <button
                type="button"
                onClick={onAddPart}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 whitespace-nowrap"
              >
                <Plus className="h-3.5 w-3.5" />
                Add Body
              </button>
            </div>

            <div className="divide-y divide-slate-100">
              {parts.map((part) => {
                const isSelected = activePart?.id === part.id;
                const activeCount = countActiveOverrides(part.overrides);
                return (
                  <div
                    key={part.id}
                    className={`flex items-center justify-between gap-3 px-5 py-3 transition-colors ${
                      isSelected ? 'bg-orange-50/70' : 'hover:bg-slate-50'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => setSelectedId(part.id)}
                      className="min-w-0 flex-1 text-left"
                    >
                      <div className="flex items-baseline gap-2">
                        <span className="truncate text-sm font-semibold text-slate-900">
                          {part.name}
                        </span>
                        <span className="font-mono text-xs text-slate-500">
                          id:{part.transientId}
                        </span>
                      </div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-slate-500">
                        <span className="font-mono text-slate-700">{part.overrides.subtype}</span>
                        <span aria-hidden="true">·</span>
                        <span>
                          {activeCount} {activeCount === 1 ? 'override' : 'overrides'}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className="font-mono tabular-nums">
                          {part.geometry.size.join('×')} mm
                        </span>
                      </div>
                    </button>

                    {parts.length > 1 && (
                      <button
                        type="button"
                        aria-label={`Remove ${part.name}`}
                        onClick={() => {
                          onDeletePart(part.id);
                          if (selectedId === part.id) {
                            const next = parts.find((p) => p.id !== part.id);
                            if (next) setSelectedId(next.id);
                          }
                        }}
                        className="rounded-md p-1.5 text-slate-400 transition-colors hover:bg-red-50 hover:text-red-600"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {/* Selected Part 8-Key OrcaPartConfig Editor */}
          {activePart && (
            <div className="rounded-xl border border-slate-200 bg-white p-5">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-4">
                <div className="min-w-0 flex-1">
                  <label htmlFor="part-name-input" className="block text-xs font-medium text-slate-500">
                    Part Name
                  </label>
                  <input
                    id="part-name-input"
                    type="text"
                    value={activePart.name}
                    onChange={(e) =>
                      onUpdatePart(activePart.id, (prev) => ({ ...prev, name: e.target.value }))
                    }
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-medium text-slate-900 focus:border-orange-500 focus:outline-none"
                  />
                </div>

                <div className="w-48">
                  <label htmlFor="part-subtype-select" className="block text-xs font-medium text-slate-500">
                    Part Role (subtype)
                  </label>
                  <select
                    id="part-subtype-select"
                    value={activePart.overrides.subtype}
                    onChange={(e) => updateOverride('subtype', e.target.value as OrcaPartSubtype)}
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-sm text-slate-900 focus:border-orange-500 focus:outline-none"
                  >
                    {ORCA_SUBTYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <p className="mt-3 text-xs text-slate-500">
                Only toggled parameters are written to <code className="font-mono">orca_config</code>.
                Untoggled keys inherit from your base Orca process JSON.
              </p>

              <div className="mt-4 divide-y divide-slate-100">
                {/* 1. Wall Loops */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.wall_loops.enabled}
                      onChange={(e) =>
                        updateOverride('wall_loops', {
                          ...activePart.overrides.wall_loops,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Wall Loops</span>
                  </label>
                  <input
                    type="number"
                    aria-label="Wall Loops value"
                    min={1}
                    max={20}
                    disabled={!activePart.overrides.wall_loops.enabled}
                    value={activePart.overrides.wall_loops.value}
                    onChange={(e) =>
                      updateOverride('wall_loops', {
                        ...activePart.overrides.wall_loops,
                        value: Number(e.target.value) || 1,
                      })
                    }
                    className="w-24 rounded-md border border-slate-300 px-2.5 py-1 text-right font-mono text-xs tabular-nums disabled:bg-slate-50 disabled:text-slate-400"
                  />
                </div>

                {/* 2. Sparse Infill Density */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.sparse_infill_density.enabled}
                      onChange={(e) =>
                        updateOverride('sparse_infill_density', {
                          ...activePart.overrides.sparse_infill_density,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Infill Density (%)</span>
                  </label>
                  <input
                    type="number"
                    aria-label="Infill Density percentage"
                    min={0}
                    max={100}
                    step={5}
                    disabled={!activePart.overrides.sparse_infill_density.enabled}
                    value={activePart.overrides.sparse_infill_density.value}
                    onChange={(e) =>
                      updateOverride('sparse_infill_density', {
                        ...activePart.overrides.sparse_infill_density,
                        value: Number(e.target.value),
                      })
                    }
                    className="w-24 rounded-md border border-slate-300 px-2.5 py-1 text-right font-mono text-xs tabular-nums disabled:bg-slate-50 disabled:text-slate-400"
                  />
                </div>

                {/* 3. Sparse Infill Pattern */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.sparse_infill_pattern.enabled}
                      onChange={(e) =>
                        updateOverride('sparse_infill_pattern', {
                          ...activePart.overrides.sparse_infill_pattern,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Infill Pattern</span>
                  </label>
                  <select
                    aria-label="Infill Pattern value"
                    disabled={!activePart.overrides.sparse_infill_pattern.enabled}
                    value={activePart.overrides.sparse_infill_pattern.value}
                    onChange={(e) =>
                      updateOverride('sparse_infill_pattern', {
                        ...activePart.overrides.sparse_infill_pattern,
                        value: e.target.value as OrcaInfillPattern,
                      })
                    }
                    className="w-40 rounded-md border border-slate-300 bg-white px-2.5 py-1 font-mono text-xs disabled:bg-slate-50 disabled:text-slate-400"
                  >
                    {ORCA_INFILL_PATTERNS.map((pat) => (
                      <option key={pat} value={pat}>
                        {pat}
                      </option>
                    ))}
                  </select>
                </div>

                {/* 4. Top Shell Layers */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.top_shell_layers.enabled}
                      onChange={(e) =>
                        updateOverride('top_shell_layers', {
                          ...activePart.overrides.top_shell_layers,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Top Shell Layers</span>
                  </label>
                  <input
                    type="number"
                    aria-label="Top Shell Layers value"
                    min={0}
                    max={20}
                    disabled={!activePart.overrides.top_shell_layers.enabled}
                    value={activePart.overrides.top_shell_layers.value}
                    onChange={(e) =>
                      updateOverride('top_shell_layers', {
                        ...activePart.overrides.top_shell_layers,
                        value: Number(e.target.value),
                      })
                    }
                    className="w-24 rounded-md border border-slate-300 px-2.5 py-1 text-right font-mono text-xs tabular-nums disabled:bg-slate-50 disabled:text-slate-400"
                  />
                </div>

                {/* 5. Bottom Shell Layers */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.bottom_shell_layers.enabled}
                      onChange={(e) =>
                        updateOverride('bottom_shell_layers', {
                          ...activePart.overrides.bottom_shell_layers,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Bottom Shell Layers</span>
                  </label>
                  <input
                    type="number"
                    aria-label="Bottom Shell Layers value"
                    min={0}
                    max={20}
                    disabled={!activePart.overrides.bottom_shell_layers.enabled}
                    value={activePart.overrides.bottom_shell_layers.value}
                    onChange={(e) =>
                      updateOverride('bottom_shell_layers', {
                        ...activePart.overrides.bottom_shell_layers,
                        value: Number(e.target.value),
                      })
                    }
                    className="w-24 rounded-md border border-slate-300 px-2.5 py-1 text-right font-mono text-xs tabular-nums disabled:bg-slate-50 disabled:text-slate-400"
                  />
                </div>

                {/* 6. Fuzzy Skin */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.fuzzy_skin.enabled}
                      onChange={(e) =>
                        updateOverride('fuzzy_skin', {
                          ...activePart.overrides.fuzzy_skin,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Fuzzy Skin</span>
                  </label>
                  <select
                    aria-label="Fuzzy Skin value"
                    disabled={!activePart.overrides.fuzzy_skin.enabled}
                    value={activePart.overrides.fuzzy_skin.value}
                    onChange={(e) =>
                      updateOverride('fuzzy_skin', {
                        ...activePart.overrides.fuzzy_skin,
                        value: e.target.value as OrcaFuzzySkin,
                      })
                    }
                    className="w-40 rounded-md border border-slate-300 bg-white px-2.5 py-1 font-mono text-xs disabled:bg-slate-50 disabled:text-slate-400"
                  >
                    {ORCA_FUZZY_SKIN_OPTIONS.map((opt) => (
                      <option key={opt} value={opt}>
                        {opt}
                      </option>
                    ))}
                  </select>
                </div>

                {/* 7. Filament / Extruder Slot */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.extruder.enabled}
                      onChange={(e) =>
                        updateOverride('extruder', {
                          ...activePart.overrides.extruder,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Extruder Slot</span>
                  </label>
                  <input
                    type="number"
                    aria-label="Extruder Slot value"
                    min={1}
                    max={16}
                    disabled={!activePart.overrides.extruder.enabled}
                    value={activePart.overrides.extruder.value}
                    onChange={(e) =>
                      updateOverride('extruder', {
                        ...activePart.overrides.extruder,
                        value: Number(e.target.value) || 1,
                      })
                    }
                    className="w-24 rounded-md border border-slate-300 px-2.5 py-1 text-right font-mono text-xs tabular-nums disabled:bg-slate-50 disabled:text-slate-400"
                  />
                </div>

                {/* 8. Enable Support */}
                <div className="flex items-center justify-between gap-4 py-2.5">
                  <label className="flex items-center gap-2.5 text-sm text-slate-800">
                    <input
                      type="checkbox"
                      checked={activePart.overrides.enable_support.enabled}
                      onChange={(e) =>
                        updateOverride('enable_support', {
                          ...activePart.overrides.enable_support,
                          enabled: e.target.checked,
                        })
                      }
                      className="h-4 w-4 rounded border-slate-300 accent-orange-600"
                    />
                    <span>Enable Auto Support</span>
                  </label>
                  <select
                    aria-label="Enable Auto Support value"
                    disabled={!activePart.overrides.enable_support.enabled}
                    value={activePart.overrides.enable_support.value ? '1' : '0'}
                    onChange={(e) =>
                      updateOverride('enable_support', {
                        ...activePart.overrides.enable_support,
                        value: e.target.value === '1',
                      })
                    }
                    className="w-40 rounded-md border border-slate-300 bg-white px-2.5 py-1 font-mono text-xs disabled:bg-slate-50 disabled:text-slate-400"
                  >
                    <option value="0">0 (Disabled)</option>
                    <option value="1">1 (Enabled)</option>
                  </select>
                </div>
              </div>
            </div>
          )}
        </div>

        {/* Right: Live XML / JSON / Verification & Archive Inspector */}
        <div className="flex flex-col rounded-xl border border-slate-200 bg-white lg:col-span-6">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-5 py-3">
            <div className="flex items-center gap-1 rounded-lg bg-slate-100 p-1" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === 'verify'}
                onClick={() => setRightTab('verify')}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                  rightTab === 'verify'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                .3mf Verifier
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === 'xml'}
                onClick={() => setRightTab('xml')}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                  rightTab === 'xml'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                model_settings.config
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={rightTab === 'json'}
                onClick={() => setRightTab('json')}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                  rightTab === 'json'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                orca_config JSON
              </button>
            </div>

            {rightTab !== 'verify' && (
              <button
                type="button"
                onClick={() => handleCopy(rightTab === 'xml' ? liveXml : liveReadbackJson)}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
                {copied ? 'Copied' : 'Copy'}
              </button>
            )}
          </div>

          {inspectError && (
            <div role="alert" className="mx-5 mt-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
              {inspectError}
            </div>
          )}

          {rightTab === 'verify' && (
            <div className="flex-1 p-5">
              {!inspection ? (
                <div className="flex h-full min-h-[340px] flex-col items-center justify-center text-center">
                  <h3 className="text-sm font-semibold text-slate-900">
                    Compile &amp; Verify an Orca .3mf Package
                  </h3>
                  <p className="mt-1.5 max-w-md text-xs leading-relaxed text-slate-500">
                    Run an automated 6-point OPC, XML, manifold mesh, and Z=0 grounding verification
                    on your current Print_Prep parts—or upload a ground-truth <code className="font-mono">.3mf</code>{' '}
                    exported from your desktop Orca Slicer to inspect its exact entries.
                  </p>
                  <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
                    <button
                      type="button"
                      onClick={handleCompileAndVerify}
                      className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800"
                    >
                      Compile &amp; Verify Current Parts
                    </button>
                  </div>
                </div>
              ) : (
                <div className="space-y-5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold text-slate-900">{inspection.fileName}</h3>
                      <p className="text-xs text-slate-500">
                        {inspection.files.length} archive entries · {inspection.parts.length} Orca
                        part records
                      </p>
                    </div>
                    {inspection.gcodeText && (
                      <button
                        type="button"
                        onClick={() =>
                          onLoadGcodeToViewer(inspection.gcodeText!, inspection.fileName)
                        }
                        className="rounded-lg bg-orange-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-orange-700 whitespace-nowrap"
                      >
                        Open G-Code in 3D Viewer
                      </button>
                    )}
                  </div>

                  {/* Verification Checks */}
                  <ul className="divide-y divide-slate-100 border-t border-b border-slate-200">
                    {inspection.checks.map((check) => (
                      <li key={check.id} className="flex items-start gap-3 py-2.5">
                        {check.passed ? (
                          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                        ) : (
                          <XCircle
                            className={`mt-0.5 h-4 w-4 shrink-0 ${
                              check.id === 'gcode-payload' ? 'text-slate-400' : 'text-red-600'
                            }`}
                          />
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="text-xs font-semibold text-slate-900">{check.label}</div>
                          <div className="mt-0.5 text-xs text-slate-600">{check.detail}</div>
                        </div>
                      </li>
                    ))}
                  </ul>

                  {/* Parsed Orca Parts Table */}
                  {inspection.parts.length > 0 && (
                    <div>
                      <h4 className="text-xs font-semibold text-slate-500">
                        Parsed model_settings.config Parts
                      </h4>
                      <table className="mt-2 w-full text-left text-xs">
                        <thead>
                          <tr className="border-b border-slate-200 text-slate-500">
                            <th className="py-1.5 font-medium">ID</th>
                            <th className="py-1.5 font-medium">Name</th>
                            <th className="py-1.5 font-medium">Subtype</th>
                            <th className="py-1.5 font-medium">Overrides</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {inspection.parts.map((p) => (
                            <tr key={p.id}>
                              <td className="py-2 pr-2 font-mono tabular-nums text-slate-600">
                                {p.id}
                              </td>
                              <td className="py-2 pr-2 font-medium text-slate-900">{p.name}</td>
                              <td className="py-2 pr-2 font-mono text-slate-700">{p.subtype}</td>
                              <td className="py-2 font-mono text-[11px] text-slate-600">
                                {Object.keys(p.settings).length > 0
                                  ? Object.entries(p.settings)
                                      .map(([k, v]) => `${k}=${v}`)
                                      .join(', ')
                                  : '—'}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  {/* Archive File Listing */}
                  <div>
                    <h4 className="text-xs font-semibold text-slate-500">ZIP Entries</h4>
                    <div className="mt-2 rounded-lg bg-slate-950 p-3 font-mono text-xs leading-relaxed text-slate-300">
                      {inspection.files.map((f) => (
                        <div key={f}>{f}</div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}

          {rightTab === 'xml' && (
            <div className="flex-1 overflow-auto bg-[#0f172a] p-5 rounded-b-xl">
              <pre className="font-mono text-xs leading-relaxed text-slate-200">{liveXml}</pre>
            </div>
          )}

          {rightTab === 'json' && (
            <div className="flex-1 overflow-auto bg-[#0f172a] p-5 rounded-b-xl">
              <pre className="font-mono text-xs leading-relaxed text-slate-200">
                {liveReadbackJson}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
