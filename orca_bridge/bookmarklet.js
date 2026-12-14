// Single unified OrcaBridge bookmarklet (paste as bookmark URL named "OrcaBridge"):
// Compiles a multi-part Orca .3mf from the active Onshape Part Studio without auto-opening OrcaSlicer,
// and gives you buttons to Open in Orca, Download .3mf, Slice, or Reload Latest Microversion.
javascript:(()=>{const m=location.pathname.match(/\/documents\/([^/]+)\/([wvm])\/([^/]+)\/e\/([^/]+)/);if(!m){alert('Open an Onshape Part Studio tab first.');return;}const p=new URLSearchParams(location.search);const q=new URLSearchParams({did:m[1],wvm:m[2],wvmid:m[3],eid:m[4],configuration:p.get('configuration')||''});window.open('http://127.0.0.1:8765/export?'+q.toString(),'orca_bridge_viewer');})();
