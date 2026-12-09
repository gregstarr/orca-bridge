import { useMemo, useState } from 'react';
import { Check, CheckCircle2, Copy, Download, XCircle } from 'lucide-react';
import {
  generateBookmarkletCode,
  parseOnshapeTabUrl,
} from '../core/featurescriptGenerator';
import {
  DaemonSetupConfig,
  generatePythonDaemonFiles,
  HostOS,
  OS_DEFAULTS,
} from '../core/pythonDaemonGenerator';

interface DaemonSetupWorkspaceProps {
  config: DaemonSetupConfig;
  onChangeConfig: (next: DaemonSetupConfig) => void;
  onDownloadBundle: () => void;
}

const SAMPLE_ONSHAPE_URL =
  'https://cad.onshape.com/documents/7c91f2a4b81e04d39a120b71/w/3a82d1c9f01e2b456789abcd/e/9f44e01b22c871aa001234ef?configuration=Profile%3D0.4mm_PETG';

export function DaemonSetupWorkspace({
  config,
  onChangeConfig,
  onDownloadBundle,
}: DaemonSetupWorkspaceProps) {
  const repoFiles = useMemo(() => generatePythonDaemonFiles(config), [config]);
  const [activePath, setActivePath] = useState<string>(repoFiles[0].path);
  const [testUrl, setTestUrl] = useState<string>(SAMPLE_ONSHAPE_URL);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const activeFile = repoFiles.find((f) => f.path === activePath) ?? repoFiles[0];
  const daemonUrl = `http://127.0.0.1:${config.port}`;
  const bookmarkletHref = useMemo(() => generateBookmarkletCode(daemonUrl), [daemonUrl]);
  const parsedUrl = useMemo(() => parseOnshapeTabUrl(testUrl), [testUrl]);

  const handleOsSwitch = (os: HostOS) => {
    onChangeConfig({
      ...config,
      os,
      ...OS_DEFAULTS[os],
    });
  };

  const copyValue = async (text: string, id: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      window.setTimeout(() => setCopiedId(null), 1600);
    } catch {
      // Clipboard unavailable
    }
  };

  const downloadSingleFile = (filePath: string, content: string) => {
    const fileName = filePath.split('/').pop() || 'file.txt';
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = fileName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="mx-auto flex w-full max-w-[1400px] flex-1 flex-col gap-6 px-6 py-6">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900">
            Milestones 3–5: Local Daemon &amp; Bookmarklet Setup
          </h1>
          <p className="mt-1 max-w-2xl text-sm text-slate-600">
            Configure your OS paths and Orca JSON profiles, test your Onshape URL extraction, and
            download the ready-to-run <code className="text-xs font-medium text-slate-800">orca_bridge/</code>{' '}
            FastAPI package with offline <code className="text-xs font-medium text-slate-800">pytest</code>{' '}
            verification tests.
          </p>
        </div>

        <button
          type="button"
          onClick={onDownloadBundle}
          className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 whitespace-nowrap"
        >
          <Download className="h-3.5 w-3.5" />
          Download Complete MVP Bundle (.zip)
        </button>
      </div>

      {/* Top Row: Local Environment Config + Bookmarklet Tester */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Local Path Configurator */}
        <div className="rounded-xl border border-slate-200 bg-white p-5 lg:col-span-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-sm font-semibold text-slate-900">Local Host Configuration</h2>
            <div className="flex items-center gap-1 rounded-lg bg-slate-100 p-1">
              {(['macos', 'windows', 'linux'] as HostOS[]).map((os) => (
                <button
                  key={os}
                  type="button"
                  onClick={() => handleOsSwitch(os)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap ${
                    config.os === os
                      ? 'bg-white text-slate-900 shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {os === 'macos' ? 'macOS' : os === 'windows' ? 'Windows' : 'Linux'}
                </button>
              ))}
            </div>
          </div>

          <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="text-xs text-slate-600">
              <span>Daemon Port</span>
              <input
                type="number"
                value={config.port}
                onChange={(e) =>
                  onChangeConfig({ ...config, port: Number(e.target.value) || 8765 })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs text-slate-900 tabular-nums"
              />
            </label>
            <label className="text-xs text-slate-600">
              <span>Bed Width X (mm)</span>
              <input
                type="number"
                value={config.bedWidthMm}
                onChange={(e) =>
                  onChangeConfig({ ...config, bedWidthMm: Number(e.target.value) || 250 })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs text-slate-900 tabular-nums"
              />
            </label>
            <label className="text-xs text-slate-600">
              <span>Bed Depth Y (mm)</span>
              <input
                type="number"
                value={config.bedDepthMm}
                onChange={(e) =>
                  onChangeConfig({ ...config, bedDepthMm: Number(e.target.value) || 250 })
                }
                className="mt-1 w-full rounded-lg border border-slate-300 px-2.5 py-1.5 font-mono text-xs text-slate-900 tabular-nums"
              />
            </label>
          </div>

          <div className="mt-3 space-y-2.5">
            <label className="block text-xs text-slate-600">
              <span>Orca Slicer Binary Path</span>
              <input
                type="text"
                value={config.orcaBinaryPath}
                onChange={(e) => onChangeConfig({ ...config, orcaBinaryPath: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-xs text-slate-900"
              />
            </label>
            <label className="block text-xs text-slate-600">
              <span>Printer Profile JSON</span>
              <input
                type="text"
                value={config.printerJsonPath}
                onChange={(e) => onChangeConfig({ ...config, printerJsonPath: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-xs text-slate-900"
              />
            </label>
            <label className="block text-xs text-slate-600">
              <span>Process Profile JSON</span>
              <input
                type="text"
                value={config.processJsonPath}
                onChange={(e) => onChangeConfig({ ...config, processJsonPath: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-xs text-slate-900"
              />
            </label>
            <label className="block text-xs text-slate-600">
              <span>Filament Profile JSON</span>
              <input
                type="text"
                value={config.filamentJsonPath}
                onChange={(e) => onChangeConfig({ ...config, filamentJsonPath: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-xs text-slate-900"
              />
            </label>
          </div>
        </div>

        {/* Browser Bookmarklet & URL Parser Tester */}
        <div className="flex flex-col justify-between rounded-xl border border-slate-200 bg-white p-5 lg:col-span-6">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              One-Click Browser Bookmarklet
            </h2>
            <p className="mt-1 text-xs leading-relaxed text-slate-600">
              Drag the button below to your browser bookmarks bar (or copy the{' '}
              <code className="font-mono">javascript:</code> URI into a new bookmark). Clicking it
              while viewing an Onshape Part Studio posts directly to{' '}
              <code className="font-mono text-slate-800">{daemonUrl}/api/slice</code>.
            </p>

            <div className="mt-3.5 flex flex-wrap items-center gap-2.5">
              <a
                href={bookmarkletHref}
                onClick={(e) => e.preventDefault()}
                draggable
                title="Drag this button to your browser bookmarks bar"
                className="inline-flex cursor-grab items-center gap-2 rounded-lg bg-orange-600 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-700 whitespace-nowrap"
              >
                Slice in OrcaBridge
              </a>
              <button
                type="button"
                onClick={() => copyValue(bookmarkletHref, 'bookmarklet')}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copiedId === 'bookmarklet' ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedId === 'bookmarklet' ? 'Copied Bookmarklet URI' : 'Copy Bookmarklet Code'}
              </button>
            </div>
          </div>

          <div className="mt-5 border-t border-slate-200 pt-4">
            <label htmlFor="onshape-url-tester" className="block text-xs font-semibold text-slate-800">
              Verify Onshape Tab URL Extraction
            </label>
            <input
              id="onshape-url-tester"
              type="url"
              value={testUrl}
              onChange={(e) => setTestUrl(e.target.value)}
              placeholder="https://cad.onshape.com/documents/.../w/.../e/..."
              className="mt-1.5 w-full rounded-lg border border-slate-300 px-3 py-1.5 font-mono text-xs text-slate-900"
            />

            {parsedUrl.valid ? (
              <div className="mt-3 rounded-lg bg-slate-950 p-3 font-mono text-[11px] text-slate-200">
                <div className="mb-1.5 flex items-center gap-1.5 font-sans text-xs font-medium text-emerald-400">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  Valid Part Studio payload
                </div>
                <pre className="overflow-x-auto">
                  {JSON.stringify(
                    {
                      did: parsedUrl.did,
                      wvm: parsedUrl.wvm,
                      wvmid: parsedUrl.wvmid,
                      eid: parsedUrl.eid,
                      configuration: parsedUrl.configuration,
                    },
                    null,
                    2,
                  )}
                </pre>
              </div>
            ) : (
              <div className="mt-3 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-2.5 text-xs text-red-800">
                <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
                <span>{parsedUrl.error}</span>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Bottom: Generated Python Repository Explorer */}
      <div className="grid grid-cols-1 overflow-hidden rounded-xl border border-slate-200 bg-white lg:grid-cols-12">
        <div className="border-b border-slate-200 lg:col-span-4 lg:border-r lg:border-b-0">
          <div className="border-b border-slate-200 px-4 py-3">
            <h2 className="text-xs font-semibold text-slate-900">
              Generated orca_bridge Repository ({repoFiles.length} files)
            </h2>
          </div>
          <nav aria-label="Generated Python daemon files" className="divide-y divide-slate-100">
            {repoFiles.map((file) => {
              const selected = file.path === activeFile.path;
              return (
                <button
                  key={file.path}
                  type="button"
                  onClick={() => setActivePath(file.path)}
                  className={`block w-full px-4 py-2.5 text-left transition-colors ${
                    selected ? 'bg-orange-50/70' : 'hover:bg-slate-50'
                  }`}
                >
                  <div className="font-mono text-xs font-semibold text-slate-900">{file.path}</div>
                  <div className="mt-0.5 text-[11px] text-slate-500">{file.summary}</div>
                </button>
              );
            })}
          </nav>
        </div>

        <div className="flex flex-col lg:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-5 py-3">
            <span className="font-mono text-xs font-semibold text-slate-800">
              {activeFile.path}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => copyValue(activeFile.content, activeFile.path)}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copiedId === activeFile.path ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedId === activeFile.path ? 'Copied' : 'Copy File'}
              </button>
              <button
                type="button"
                onClick={() => downloadSingleFile(activeFile.path, activeFile.content)}
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" />
                Download
              </button>
            </div>
          </div>

          <div className="max-h-[560px] flex-1 overflow-auto bg-[#0f172a] p-5">
            <pre className="font-mono text-xs leading-relaxed text-slate-200">
              {activeFile.content}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}
