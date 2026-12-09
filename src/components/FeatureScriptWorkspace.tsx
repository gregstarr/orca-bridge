import { useMemo, useState } from 'react';
import { Check, Copy, Download } from 'lucide-react';
import {
  generateOrcaPartConfigFeatureScript,
  INLINE_EVAL_FEATURESCRIPT,
} from '../core/featurescriptGenerator';

export function FeatureScriptWorkspace() {
  const [fsVersion, setFsVersion] = useState<number>(2543);
  const [highlightModifiers, setHighlightModifiers] = useState<boolean>(true);
  const [copiedTarget, setCopiedTarget] = useState<'main' | 'eval' | null>(null);

  const fsSource = useMemo(
    () => generateOrcaPartConfigFeatureScript({ fsVersion, highlightModifiers }),
    [fsVersion, highlightModifiers],
  );

  const copyText = async (text: string, target: 'main' | 'eval') => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedTarget(target);
      window.setTimeout(() => setCopiedTarget(null), 1600);
    } catch {
      // Clipboard API unavailable
    }
  };

  const downloadFs = () => {
    const blob = new Blob([fsSource], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'OrcaPartConfig.fs';
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="mx-auto flex w-full max-w-[1400px] flex-1 flex-col gap-6 px-6 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-5">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900">
            Milestone 2: Onshape OrcaPartConfig FeatureScript
          </h1>
          <p className="mt-1 max-w-2xl text-sm text-slate-600">
            Stores the 8-key <code className="text-xs font-medium text-slate-800">orca_config</code>{' '}
            dictionary directly on solid bodies via <code className="text-xs font-medium text-slate-800">setAttribute</code>,
            avoiding brittle part-name encoding and surviving parametric rebuilds.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => copyText(fsSource, 'main')}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-800 hover:bg-slate-50 whitespace-nowrap"
          >
            {copiedTarget === 'main' ? (
              <Check className="h-3.5 w-3.5 text-emerald-600" />
            ) : (
              <Copy className="h-3.5 w-3.5" />
            )}
            {copiedTarget === 'main' ? 'Copied FeatureScript' : 'Copy OrcaPartConfig.fs'}
          </button>
          <button
            type="button"
            onClick={downloadFs}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 whitespace-nowrap"
          >
            <Download className="h-3.5 w-3.5" />
            Download .fs
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Main FeatureScript Code */}
        <div className="flex flex-col overflow-hidden rounded-xl border border-slate-200 bg-white lg:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-3">
            <span className="font-mono text-xs font-medium text-slate-700">
              featurescript/OrcaPartConfig.fs
            </span>

            <div className="flex flex-wrap items-center gap-4 text-xs">
              <label className="flex items-center gap-2 text-slate-700">
                <span>Std Library</span>
                <select
                  aria-label="FeatureScript Standard Library Version"
                  value={fsVersion}
                  onChange={(e) => setFsVersion(Number(e.target.value))}
                  className="rounded-md border border-slate-300 bg-white px-2 py-1 font-mono text-xs"
                >
                  <option value={2543}>2543 (Current)</option>
                  <option value={2489}>2489</option>
                  <option value={2399}>2399</option>
                </select>
              </label>

              <label className="flex items-center gap-2 text-slate-700">
                <input
                  type="checkbox"
                  checked={highlightModifiers}
                  onChange={(e) => setHighlightModifiers(e.target.checked)}
                  className="h-3.5 w-3.5 accent-orange-600"
                />
                <span>Tint modifier volumes translucent</span>
              </label>
            </div>
          </div>

          <div className="max-h-[640px] overflow-auto bg-[#0f172a] p-5">
            <pre className="font-mono text-xs leading-relaxed text-slate-200">{fsSource}</pre>
          </div>
        </div>

        {/* Right Column: Setup Steps + Readback Lambda */}
        <div className="flex flex-col gap-6 lg:col-span-4">
          <div className="rounded-xl border border-slate-200 bg-white p-5">
            <h2 className="text-sm font-semibold text-slate-900">Onshape Installation Steps</h2>
            <ol className="mt-3 space-y-3 text-xs leading-relaxed text-slate-600">
              <li>
                <span className="font-semibold text-slate-900">1. Create a Feature Studio.</span>{' '}
                In Onshape, click <code className="font-mono text-slate-800">+</code> →{' '}
                <code className="font-mono text-slate-800">Create Feature Studio</code> and name it{' '}
                <code className="font-mono text-slate-800">OrcaPartConfig</code>.
              </li>
              <li>
                <span className="font-semibold text-slate-900">2. Paste and Commit.</span> Replace
                the template with <code className="font-mono text-slate-800">OrcaPartConfig.fs</code>,
                press Commit, and create a named Version (e.g. <code className="font-mono">v1.0</code>).
              </li>
              <li>
                <span className="font-semibold text-slate-900">3. Tag Print_Prep Bodies.</span> Add
                the custom feature to your toolbar, select your primary body and overlapping modifier
                solids in <code className="font-mono text-slate-800">Print_Prep</code>, and toggle
                only the keys you want to override.
              </li>
            </ol>
          </div>

          <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
            <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3">
              <div>
                <h2 className="text-xs font-semibold text-slate-900">
                  Deterministic transientId Readback
                </h2>
                <p className="text-[11px] text-slate-500">
                  Evaluated by Layer 2 against locked microversion m/&#123;mid&#125;
                </p>
              </div>
              <button
                type="button"
                onClick={() => copyText(INLINE_EVAL_FEATURESCRIPT, 'eval')}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                {copiedTarget === 'eval' ? (
                  <Check className="h-3.5 w-3.5 text-emerald-600" />
                ) : (
                  <Copy className="h-3.5 w-3.5" />
                )}
                {copiedTarget === 'eval' ? 'Copied' : 'Copy'}
              </button>
            </div>
            <div className="overflow-auto bg-[#0f172a] p-4">
              <pre className="font-mono text-[11px] leading-relaxed text-slate-200">
                {INLINE_EVAL_FEATURESCRIPT}
              </pre>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
