export default function App() {
  return (
    <main className="min-h-screen bg-slate-50 px-6 py-16 text-slate-900">
      <div className="mx-auto max-w-2xl space-y-6">
        <header className="space-y-2 border-b border-slate-200 pb-5">
          <h1 className="font-display text-2xl font-bold tracking-tight text-slate-900">
            OrcaBridge
          </h1>
          <p className="text-sm leading-relaxed text-slate-600">
            The browser workbench has been removed. Active tooling lives directly in{' '}
            <code className="font-mono text-xs text-slate-800">featurescript/</code> and{' '}
            <code className="font-mono text-xs text-slate-800">orca_bridge/</code>.
          </p>
        </header>

        <section className="space-y-3 text-sm text-slate-700">
          <h2 className="text-xs font-semibold tracking-wider text-slate-500 uppercase">
            Active Project Directories
          </h2>
          <ul className="space-y-2">
            <li className="rounded-lg border border-slate-200 bg-white px-4 py-3">
              <div className="font-mono text-xs font-semibold text-slate-900">featurescript/</div>
              <p className="mt-1 text-xs text-slate-600">
                Onshape FeatureScript 3132 toolkit: OrcaPartConfig, PrintPlateArrange,
                OrcaSmartSupport, AntiWobbleFin, and CouponCrop.
              </p>
            </li>
            <li className="rounded-lg border border-slate-200 bg-white px-4 py-3">
              <div className="font-mono text-xs font-semibold text-slate-900">orca_bridge/</div>
              <p className="mt-1 text-xs text-slate-600">
                Local Python FastAPI daemon, Onshape microversion client, .3mf compiler, headless
                Orca Slicer runner, bookmarklet, and standalone local 3D G-code viewer.
              </p>
            </li>
          </ul>
        </section>
      </div>
    </main>
  );
}
