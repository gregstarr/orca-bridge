import { ChangeEvent, useRef, useState } from 'react';
import { Upload, RotateCcw, AlertTriangle, CheckCircle2 } from 'lucide-react';
import {
  FEATURE_COLORS,
  FEATURE_LABELS,
  GcodeFeatureType,
  ParsedGcodeModel,
} from '../core/gcodeParser';
import { PrintPrepPart, serializeOrcaConfig } from '../core/orcaSchema';
import { inspectThreeMfArchive } from '../core/threemfCompiler';
import { GcodeViewport3D } from './GcodeViewport3D';

interface ViewerWorkspaceProps {
  model: ParsedGcodeModel;
  sourceLabel: string;
  parts: PrintPrepPart[];
  bedWidthMm: number;
  bedDepthMm: number;
  minLayer: number;
  maxLayer: number;
  onMinLayerChange: (layer: number) => void;
  onMaxLayerChange: (layer: number) => void;
  onLoadGcode: (gcodeText: string, label: string) => void;
  onResetSample: () => void;
  onOpenPrintPrep: () => void;
}

const LEGEND_FEATURES: GcodeFeatureType[] = [
  'outer_wall',
  'inner_wall',
  'infill',
  'solid_infill',
  'overhang',
  'bridge',
  'support',
];

export function ViewerWorkspace({
  model,
  sourceLabel,
  parts,
  bedWidthMm,
  bedDepthMm,
  minLayer,
  maxLayer,
  onMinLayerChange,
  onMaxLayerChange,
  onLoadGcode,
  onResetSample,
  onOpenPrintPrep,
}: ViewerWorkspaceProps) {
  const [showTravel, setShowTravel] = useState(false);
  const [colorByFeature, setColorByFeature] = useState(true);
  const [showModifiers, setShowModifiers] = useState(true);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleFileChange = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploadError(null);

    try {
      const lower = file.name.toLowerCase();
      if (lower.endsWith('.3mf')) {
        const buffer = await file.arrayBuffer();
        const inspected = await inspectThreeMfArchive(buffer, file.name);
        if (!inspected.gcodeText) {
          setUploadError(
            `${file.name} does not contain Metadata/plate_1.gcode. Export a sliced .gcode.3mf from Orca Slicer or inspect it in Print Prep.`,
          );
          return;
        }
        onLoadGcode(inspected.gcodeText, file.name);
      } else {
        const text = await file.text();
        if (!text.includes('G1') && !text.includes('G0')) {
          setUploadError(`${file.name} does not appear to contain G0/G1 toolpath moves.`);
          return;
        }
        onLoadGcode(text, file.name);
      }
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : 'Unable to parse uploaded file.');
    } finally {
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col lg:flex-row lg:overflow-hidden">
      {/* Main 3D Toolpath Viewport */}
      <section
        aria-label="3D G-code toolpath viewport"
        className="relative flex min-h-[460px] flex-1 flex-col overflow-hidden lg:h-full"
      >
        <GcodeViewport3D
          model={model}
          parts={parts}
          bedWidthMm={bedWidthMm}
          bedDepthMm={bedDepthMm}
          minLayer={minLayer}
          maxLayer={maxLayer}
          showTravel={showTravel}
          colorByFeature={colorByFeature}
          showModifiers={showModifiers}
          onMinLayerChange={onMinLayerChange}
          onMaxLayerChange={onMaxLayerChange}
          onToggleTravel={() => setShowTravel((v) => !v)}
          onToggleColorMode={() => setColorByFeature((v) => !v)}
          onToggleModifiers={() => setShowModifiers((v) => !v)}
        />
      </section>

      {/* Telemetry & Override Verification Sidebar */}
      <aside className="w-full shrink-0 overflow-y-auto border-t border-slate-200 bg-white lg:h-full lg:w-96 lg:border-t-0 lg:border-l">
        <div className="divide-y divide-slate-200">
          {/* Source & Upload Controls */}
          <div className="p-5">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h1 className="text-base font-semibold tracking-tight text-slate-900">
                  Sliced Toolpath Preview
                </h1>
                <p className="mt-0.5 truncate text-xs text-slate-500" title={sourceLabel}>
                  {sourceLabel}
                </p>
              </div>
              <button
                type="button"
                onClick={onResetSample}
                title="Load reference Print_Prep bracket slice"
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 whitespace-nowrap shrink-0"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Reset
              </button>
            </div>

            <div className="mt-3.5 flex items-center gap-2">
              <input
                ref={fileInputRef}
                type="file"
                accept=".gcode,.gco,.g,.3mf"
                onChange={handleFileChange}
                className="hidden"
                aria-hidden="true"
                tabIndex={-1}
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-800 transition-colors hover:bg-slate-100 whitespace-nowrap"
              >
                <Upload className="h-3.5 w-3.5 text-slate-600" />
                Load .gcode or .gcode.3mf
              </button>
            </div>

            {uploadError && (
              <div
                role="alert"
                className="mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
              >
                {uploadError}
              </div>
            )}
          </div>

          {/* Print Telemetry Grid */}
          <div className="p-5">
            <h2 className="text-xs font-semibold text-slate-500">Print Telemetry</h2>
            <p className="mt-1 text-xs text-slate-600">{model.stats.profileName}</p>

            <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-3 border-t border-slate-100 pt-3">
              <div>
                <dt className="text-xs text-slate-500">Estimated Time</dt>
                <dd className="mt-0.5 font-mono text-base font-semibold text-slate-900 tabular-nums">
                  {model.stats.estimatedTimeLabel}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Filament Mass</dt>
                <dd className="mt-0.5 font-mono text-base font-semibold text-slate-900 tabular-nums">
                  {model.stats.filamentWeightG.toFixed(1)} g
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Filament Length</dt>
                <dd className="mt-0.5 font-mono text-base font-semibold text-slate-900 tabular-nums">
                  {model.stats.filamentLengthM.toFixed(2)} m
                </dd>
              </div>
              <div>
                <dt className="text-xs text-slate-500">Layer Count</dt>
                <dd className="mt-0.5 font-mono text-base font-semibold text-slate-900 tabular-nums">
                  {model.stats.totalLayers}
                </dd>
              </div>
            </dl>

            {/* G-code DRC Check Summary */}
            <div className="mt-4 border-t border-slate-100 pt-3">
              {model.stats.thinWallWarnings.length === 0 ? (
                <div className="flex items-start gap-2 text-xs text-emerald-800">
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                  <span>
                    Outer walls intact across all {model.stats.totalLayers} layers ·{' '}
                    {model.stats.bridgeLayers} bridged layers · {model.stats.overhangLayers}{' '}
                    overhang layers.
                  </span>
                </div>
              ) : (
                <ul className="space-y-1.5 text-xs text-amber-900">
                  {model.stats.thinWallWarnings.map((warn) => (
                    <li key={warn} className="flex items-start gap-2">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                      <span>{warn}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          {/* Toolpath Feature Breakdown */}
          <div className="p-5">
            <h2 className="text-xs font-semibold text-slate-500">Toolpath Breakdown</h2>
            <table className="mt-2.5 w-full text-xs">
              <tbody>
                {LEGEND_FEATURES.map((feat) => {
                  const len = model.stats.featureLengthsMm[feat];
                  if (len <= 0) return null;
                  return (
                    <tr key={feat} className="border-b border-slate-100 last:border-b-0">
                      <td className="py-1.5 pr-2">
                        <span className="inline-flex items-center gap-2 text-slate-700">
                          <span
                            className="inline-block h-2.5 w-2.5 rounded-xs shrink-0"
                            style={{ backgroundColor: FEATURE_COLORS[feat] }}
                            aria-hidden="true"
                          />
                          {FEATURE_LABELS[feat]}
                        </span>
                      </td>
                      <td className="py-1.5 text-right font-mono text-slate-600 tabular-nums">
                        {(len / 1000).toFixed(2)} m
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          {/* Active Onshape Part Overrides */}
          <div className="p-5">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-xs font-semibold text-slate-500">Onshape Part Overrides</h2>
              <button
                type="button"
                onClick={onOpenPrintPrep}
                className="text-xs font-medium text-orange-700 hover:text-orange-800 whitespace-nowrap"
              >
                Edit in Print Prep
              </button>
            </div>

            <div className="mt-2.5 divide-y divide-slate-100">
              {parts.map((part) => {
                const cfg = serializeOrcaConfig(part.overrides);
                const extraEntries = Object.entries(cfg).filter(([k]) => k !== 'subtype');
                return (
                  <div key={part.id} className="py-2.5 first:pt-1 last:pb-0">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-900 truncate">
                        {part.name}
                      </span>
                      <span className="font-mono text-[11px] text-slate-500 whitespace-nowrap">
                        {cfg.subtype}
                      </span>
                    </div>
                    <p className="mt-1 font-mono text-[11px] text-slate-600 leading-relaxed">
                      {extraEntries.length > 0
                        ? extraEntries.map(([k, v]) => `${k}=${v}`).join(' · ')
                        : 'Inherits base Orca process JSON'}
                    </p>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </aside>
    </div>
  );
}
