// Single unified OrcaBridge bookmarklet (copy the `javascript:...` line below as a bookmark URL named "OrcaBridge").
// Compiles a multi-part Orca .3mf from the active Onshape Part Studio without auto-opening OrcaSlicer,
// and opens the local Export Hub to Open in Orca, Download .3mf, Slice, or Reload Latest Microversion.
//
// Custom host/port: if you changed `server.host` or `server.port` in `orca_bridge/config.yaml`,
// replace `http://127.0.0.1:8765` inside the `javascript:` line below with your daemon URL.
javascript:(()=>{const HOST='http://127.0.0.1:8765';const m=location.pathname.match(/\/documents\/([^/]+)\/([wvm])\/([^/]+)\/e\/([^/]+)/);if(!/(^|\.)onshape\.com$/i.test(location.hostname)||!m){alert('Open an Onshape Part Studio tab (https://cad.onshape.com/documents/.../e/...) first.');return;}const p=new URLSearchParams(location.search);const label=(document.title||'').replace(/\s*\|\s*Onshape\s*$/i,'').trim();const q=new URLSearchParams({did:m[1],wvm:m[2],wvmid:m[3],eid:m[4],configuration:p.get('configuration')||'',label});const url=HOST+'/export?'+q.toString();const tab='orca_bridge_'+m[1].slice(0,8)+'_'+m[4].slice(0,8);const w=window.open(url,tab);if(w){w.focus();}else{alert('Popup blocked by browser. Allow popups for Onshape or open:\n'+url);}})();
