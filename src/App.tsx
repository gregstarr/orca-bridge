/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import { useMemo, useState } from 'react';
import { Download } from 'lucide-react';
import {
  generateSampleOrcaGcode,
  parseOrcaGcode,
} from './core/gcodeParser';
import {
  INITIAL_PRINT_PREP_PARTS,
  PrintPrepPart,
} from './core/orcaSchema';
import {
  buildMvpZipBundle,
  createDefaultDaemonConfig,
  DaemonSetupConfig,
} from './core/pythonDaemonGenerator';
import { ViewerWorkspace } from './components/ViewerWorkspace';
import { PrintPrepWorkspace } from './components/PrintPrepWorkspace';
import { FeatureScriptWorkspace } from './components/FeatureScriptWorkspace';
import { DaemonSetupWorkspace } from './components/DaemonSetupWorkspace';

type WorkspaceTab = 'viewer' | 'print-prep' | 'featurescript' | 'daemon';

const NAV_TABS: { id: WorkspaceTab; label: string }[] = [
  { id: 'viewer', label: '3D Viewer' },
  { id: 'print-prep', label: 'Print Prep' },
  { id: 'featurescript', label: 'FeatureScript' },
  { id: 'daemon', label: 'Daemon & Setup' },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<WorkspaceTab>('viewer');
  const [parts, setParts] = useState<PrintPrepPart[]>(INITIAL_PRINT_PREP_PARTS);
  const [daemonConfig, setDaemonConfig] = useState<DaemonSetupConfig>(() =>
    createDefaultDaemonConfig('macos'),
  );

  // Uploaded custom G-code overrides the procedurally sliced reference bracket
  const [customGcode, setCustomGcode] = useState<{ text: string; label: string } | null>(null);
  const [downloadingZip, setDownloadingZip] = useState(false);

  const gcodeSource = useMemo(() => {
    if (customGcode) return customGcode;
    const primary = parts.find((p) => p.overrides.subtype === 'normal_part') ?? parts[0];
    const mod = parts.find((p) => p.overrides.subtype === 'modifier_part');
    const text = generateSampleOrcaGcode({
      wallLoops: primary?.overrides.wall_loops.enabled ? primary.overrides.wall_loops.value : 4,
      modifierWallLoops: mod?.overrides.wall_loops.enabled ? mod.overrides.wall_loops.value : 6,
      infillDensityPct: primary?.overrides.sparse_infill_density.enabled
        ? primary.overrides.sparse_infill_density.value
        : 25,
      layerHeight: 0.4,
    });
    return {
      text,
      label: 'Reference Slice · Print_Prep (3 bodies)',
    };
  }, [customGcode, parts]);

  const parsedGcode = useMemo(() => parseOrcaGcode(gcodeSource.text), [gcodeSource.text]);

  const [minLayer, setMinLayer] = useState<number>(1);
  const [maxLayer, setMaxLayer] = useState<number>(() =>
    Math.max(1, parsedGcode.stats.totalLayers),
  );

  const totalLayers = Math.max(1, parsedGcode.stats.totalLayers);
  const clampedMaxLayer = Math.min(maxLayer, totalLayers);
  const clampedMinLayer = Math.min(minLayer, clampedMaxLayer);

  const handleLoadGcode = (text: string, label: string) => {
    const parsed = parseOrcaGcode(text);
    setCustomGcode({ text, label });
    setMinLayer(1);
    setMaxLayer(Math.max(1, parsed.stats.totalLayers));
    setActiveTab('viewer');
  };

  const handleResetSample = () => {
    setCustomGcode(null);
    setMinLayer(1);
    setMaxLayer(45);
  };

  const handleUpdatePart = (id: string, updater: (prev: PrintPrepPart) => PrintPrepPart) => {
    setParts((prev) => prev.map((p) => (p.id === id ? updater(p) : p)));
  };

  const handleAddPart = () => {
    const nextIdx = parts.length + 1;
    const newPart: PrintPrepPart = {
      id: `part-${Date.now()}`,
      transientId: `JH${String.fromCharCode(65 + ((nextIdx + 8) % 26))}`,
      name: `Modifier_Zone_${nextIdx}`,
      description: 'Custom Print_Prep volume',
      geometry: {
        kind: 'box',
        size: [16, 16, 10],
        position: [0, 12, 5],
      },
      overrides: {
        subtype: 'modifier_part',
        wall_loops: { enabled: true, value: 5 },
        sparse_infill_density: { enabled: true, value: 60 },
        sparse_infill_pattern: { enabled: false, value: 'gyroid' },
        top_shell_layers: { enabled: false, value: 5 },
        bottom_shell_layers: { enabled: false, value: 4 },
        fuzzy_skin: { enabled: false, value: 'outside' },
        extruder: { enabled: false, value: 1 },
        enable_support: { enabled: false, value: false },
      },
    };
    setParts((prev) => [...prev, newPart]);
  };

  const handleDeletePart = (id: string) => {
    setParts((prev) => prev.filter((p) => p.id !== id));
  };

  const handleDownloadMvpZip = async () => {
    setDownloadingZip(true);
    try {
      const blob = await buildMvpZipBundle(daemonConfig, parts);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'orca_bridge_mvp.zip';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } finally {
      setDownloadingZip(false);
    }
  };

  return (
    <div
      className={`flex flex-col bg-slate-50 text-slate-900 ${
        activeTab === 'viewer' ? 'min-h-screen lg:h-screen lg:overflow-hidden' : 'min-h-screen'
      }`}
    >
      {/* Top Bar Contract: 3 zones separated by gap-8 */}
      <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between gap-8 border-b border-slate-200 bg-white px-6">
        {/* Zone 1: Single text element wordmark */}
        <a
          href="#viewer"
          onClick={(e) => {
            e.preventDefault();
            setActiveTab('viewer');
          }}
          className="font-display text-lg font-bold tracking-tight text-slate-900 whitespace-nowrap shrink-0"
        >
          OrcaBridge
        </a>

        {/* Zone 2: 4 concise single-line navigation links */}
        <nav aria-label="Workspace navigation" className="flex items-center gap-6 overflow-x-auto">
          {NAV_TABS.map((tab) => {
            const isActive = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                aria-current={isActive ? 'page' : undefined}
                onClick={() => setActiveTab(tab.id)}
                className={`relative py-4 text-sm font-medium transition-colors whitespace-nowrap shrink-0 ${
                  isActive
                    ? 'text-slate-900 after:absolute after:right-0 after:bottom-0 after:left-0 after:h-0.5 after:bg-orange-600'
                    : 'text-slate-500 hover:text-slate-900'
                }`}
              >
                {tab.label}
              </button>
            );
          })}
        </nav>

        {/* Zone 3: 1 primary action */}
        <div className="shrink-0">
          <button
            type="button"
            onClick={handleDownloadMvpZip}
            disabled={downloadingZip}
            className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white transition-colors hover:bg-slate-800 disabled:opacity-60 whitespace-nowrap shrink-0"
          >
            <Download className="h-3.5 w-3.5" />
            {downloadingZip ? 'Packing Zip…' : 'Download MVP Zip'}
          </button>
        </div>
      </header>

      {/* Main Content Area */}
      <main
        className={`flex flex-1 flex-col ${
          activeTab === 'viewer' ? 'min-h-0 lg:overflow-hidden' : ''
        }`}
      >
        {activeTab === 'viewer' && (
          <ViewerWorkspace
            model={parsedGcode}
            sourceLabel={gcodeSource.label}
            parts={parts}
            bedWidthMm={daemonConfig.bedWidthMm}
            bedDepthMm={daemonConfig.bedDepthMm}
            minLayer={clampedMinLayer}
            maxLayer={clampedMaxLayer}
            onMinLayerChange={setMinLayer}
            onMaxLayerChange={setMaxLayer}
            onLoadGcode={handleLoadGcode}
            onResetSample={handleResetSample}
            onOpenPrintPrep={() => setActiveTab('print-prep')}
          />
        )}

        {activeTab === 'print-prep' && (
          <PrintPrepWorkspace
            parts={parts}
            bedWidthMm={daemonConfig.bedWidthMm}
            bedDepthMm={daemonConfig.bedDepthMm}
            onUpdatePart={handleUpdatePart}
            onAddPart={handleAddPart}
            onDeletePart={handleDeletePart}
            onLoadGcodeToViewer={handleLoadGcode}
          />
        )}

        {activeTab === 'featurescript' && <FeatureScriptWorkspace />}

        {activeTab === 'daemon' && (
          <DaemonSetupWorkspace
            config={daemonConfig}
            onChangeConfig={setDaemonConfig}
            onDownloadBundle={handleDownloadMvpZip}
          />
        )}
      </main>
    </div>
  );
}
