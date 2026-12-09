export interface ParsedOnshapeUrl {
  valid: boolean;
  did?: string;
  wvm?: 'w' | 'v';
  wvmid?: string;
  eid?: string;
  configuration?: string;
  error?: string;
}

export function parseOnshapeTabUrl(urlInput: string): ParsedOnshapeUrl {
  const trimmed = urlInput.trim();
  if (!trimmed) {
    return { valid: false, error: 'Paste an Onshape Part Studio URL to test extraction.' };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { valid: false, error: 'URL is not a valid web address (expected https://cad.onshape.com/...).' };
  }

  const match = parsed.pathname.match(/\/documents\/([^/]+)\/([wv])\/([^/]+)\/e\/([^/]+)/);
  if (!match) {
    return {
      valid: false,
      error: 'Could not find /documents/{did}/{w|v}/{wvmid}/e/{eid} in URL path.',
    };
  }

  return {
    valid: true,
    did: match[1],
    wvm: match[2] as 'w' | 'v',
    wvmid: match[3],
    eid: match[4],
    configuration: parsed.searchParams.get('configuration') || '',
  };
}

export function generateBookmarkletCode(daemonBaseUrl: string): string {
  const cleanBase = daemonBaseUrl.replace(/\/+$/, '');
  const source = `(async()=>{const m=location.pathname.match(/\\/documents\\/([^/]+)\\/([wv])\\/([^/]+)\\/e\\/([^/]+)/);if(!m){alert('Open an Onshape Part Studio tab first.');return;}const p=new URLSearchParams(location.search);const payload={did:m[1],wvm:m[2],wvmid:m[3],eid:m[4],configuration:p.get('configuration')||''};try{const r=await fetch('${cleanBase}/api/slice',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Slice failed');window.open('${cleanBase}/viewer/'+d.job_id,'orca_bridge_viewer');}catch(e){alert('OrcaBridge error: '+e.message);}})();`;
  return `javascript:${source}`;
}

export const INLINE_EVAL_FEATURESCRIPT = `function(context is Context, queries is map)
{
    var result = {};
    var query = qHasAttribute(
        qAllModifiableSolidBodies(),
        "orca_config"
    );
    var taggedBodies = evaluateQuery(context, query);
    for (var body in taggedBodies)
    {
        var attrs = getAttributes(context, {
            "entities" : body,
            "name" : "orca_config"
        });
        if (size(attrs) > 0)
        {
            // Last applied OrcaPartConfig wins
            result[body.transientId] = attrs[size(attrs) - 1];
        }
    }
    return result;
}`;

export function generateOrcaPartConfigFeatureScript(options?: {
  fsVersion?: number;
  highlightModifiers?: boolean;
}): string {
  const version = options?.fsVersion ?? 2543;
  const highlightModifiers = options?.highlightModifiers ?? true;

  return `FeatureScript ${version};
import(path : "onshape/std/common.fs", version : "${version}.0");

/**
 * OrcaPartConfig (MVP v1.0)
 * Attaches non-destructive per-body Orca Slicer metadata ("orca_config") to solid bodies
 * in an Onshape Print_Prep Part Studio. Only toggled overrides are written to the attribute
 * map so untoggled parameters inherit cleanly from your base Orca process JSON.
 */

export enum OrcaPartSubtype
{
    annotation { "Name" : "Normal Part" }
    NORMAL_PART,
    annotation { "Name" : "Modifier Volume" }
    MODIFIER_PART,
    annotation { "Name" : "Negative Volume" }
    NEGATIVE_PART,
    annotation { "Name" : "Support Blocker" }
    SUPPORT_BLOCKER,
    annotation { "Name" : "Support Enforcer" }
    SUPPORT_ENFORCER
}

export enum OrcaInfillPattern
{
    annotation { "Name" : "Gyroid" }
    GYROID,
    annotation { "Name" : "Grid" }
    GRID,
    annotation { "Name" : "Cubic" }
    CUBIC,
    annotation { "Name" : "Rectilinear" }
    RECTILINEAR,
    annotation { "Name" : "Aligned Rectilinear" }
    ALIGNEDRECTILINEAR,
    annotation { "Name" : "Triangles" }
    TRIANGLES
}

export enum OrcaFuzzySkin
{
    annotation { "Name" : "None" }
    NONE,
    annotation { "Name" : "Outside Walls Only" }
    OUTSIDE,
    annotation { "Name" : "All Walls" }
    ALL
}

const SUBTYPE_MAP = {
    (OrcaPartSubtype.NORMAL_PART) : "normal_part",
    (OrcaPartSubtype.MODIFIER_PART) : "modifier_part",
    (OrcaPartSubtype.NEGATIVE_PART) : "negative_part",
    (OrcaPartSubtype.SUPPORT_BLOCKER) : "support_blocker",
    (OrcaPartSubtype.SUPPORT_ENFORCER) : "support_enforcer"
};

const INFILL_PATTERN_MAP = {
    (OrcaInfillPattern.GYROID) : "gyroid",
    (OrcaInfillPattern.GRID) : "grid",
    (OrcaInfillPattern.CUBIC) : "cubic",
    (OrcaInfillPattern.RECTILINEAR) : "rectilinear",
    (OrcaInfillPattern.ALIGNEDRECTILINEAR) : "alignedrectilinear",
    (OrcaInfillPattern.TRIANGLES) : "triangles"
};

const FUZZY_SKIN_MAP = {
    (OrcaFuzzySkin.NONE) : "none",
    (OrcaFuzzySkin.OUTSIDE) : "outside",
    (OrcaFuzzySkin.ALL) : "all"
};

annotation { "Feature Type Name" : "Orca Part Config" }
export const orcaPartConfig = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Target solid bodies", "Filter" : EntityType.BODY && BodyType.SOLID }
        definition.parts is Query;

        annotation { "Name" : "Part Role (subtype)", "Default" : OrcaPartSubtype.NORMAL_PART }
        definition.subtype is OrcaPartSubtype;

        // 1. Wall Loops
        annotation { "Name" : "Override Wall Loops", "Default" : false }
        definition.overrideWallLoops is boolean;
        if (definition.overrideWallLoops)
        {
            annotation { "Name" : "Wall Loops" }
            isInteger(definition.wallLoops, { (unitless) : [1, 4, 20] } as IntegerBoundSpec);
        }

        // 2. Sparse Infill Density
        annotation { "Name" : "Override Infill Density", "Default" : false }
        definition.overrideInfillDensity is boolean;
        if (definition.overrideInfillDensity)
        {
            annotation { "Name" : "Infill Density (%)" }
            isInteger(definition.infillDensityPct, { (unitless) : [0, 25, 100] } as IntegerBoundSpec);
        }

        // 3. Sparse Infill Pattern
        annotation { "Name" : "Override Infill Pattern", "Default" : false }
        definition.overrideInfillPattern is boolean;
        if (definition.overrideInfillPattern)
        {
            annotation { "Name" : "Infill Pattern", "Default" : OrcaInfillPattern.GYROID }
            definition.infillPattern is OrcaInfillPattern;
        }

        // 4. Top Shell Layers
        annotation { "Name" : "Override Top Shell Layers", "Default" : false }
        definition.overrideTopShells is boolean;
        if (definition.overrideTopShells)
        {
            annotation { "Name" : "Top Shell Layers" }
            isInteger(definition.topShellLayers, { (unitless) : [0, 5, 20] } as IntegerBoundSpec);
        }

        // 5. Bottom Shell Layers
        annotation { "Name" : "Override Bottom Shell Layers", "Default" : false }
        definition.overrideBottomShells is boolean;
        if (definition.overrideBottomShells)
        {
            annotation { "Name" : "Bottom Shell Layers" }
            isInteger(definition.bottomShellLayers, { (unitless) : [0, 4, 20] } as IntegerBoundSpec);
        }

        // 6. Fuzzy Skin
        annotation { "Name" : "Override Fuzzy Skin", "Default" : false }
        definition.overrideFuzzySkin is boolean;
        if (definition.overrideFuzzySkin)
        {
            annotation { "Name" : "Fuzzy Skin", "Default" : OrcaFuzzySkin.OUTSIDE }
            definition.fuzzySkin is OrcaFuzzySkin;
        }

        // 7. Filament / Extruder Slot
        annotation { "Name" : "Override Extruder Slot", "Default" : false }
        definition.overrideExtruder is boolean;
        if (definition.overrideExtruder)
        {
            annotation { "Name" : "Extruder / Filament Slot" }
            isInteger(definition.extruder, { (unitless) : [1, 1, 16] } as IntegerBoundSpec);
        }

        // 8. Enable Support
        annotation { "Name" : "Override Auto Support", "Default" : false }
        definition.overrideEnableSupport is boolean;
        if (definition.overrideEnableSupport)
        {
            annotation { "Name" : "Enable Support", "Default" : false }
            definition.enableSupport is boolean;
        }
    }
    {
        var configMap = {
            "subtype" : SUBTYPE_MAP[definition.subtype]
        };

        if (definition.overrideWallLoops)
        {
            configMap["wall_loops"] = toString(definition.wallLoops);
        }
        if (definition.overrideInfillDensity)
        {
            configMap["sparse_infill_density"] = toString(definition.infillDensityPct) ~ "%";
        }
        if (definition.overrideInfillPattern)
        {
            configMap["sparse_infill_pattern"] = INFILL_PATTERN_MAP[definition.infillPattern];
        }
        if (definition.overrideTopShells)
        {
            configMap["top_shell_layers"] = toString(definition.topShellLayers);
        }
        if (definition.overrideBottomShells)
        {
            configMap["bottom_shell_layers"] = toString(definition.bottomShellLayers);
        }
        if (definition.overrideFuzzySkin)
        {
            configMap["fuzzy_skin"] = FUZZY_SKIN_MAP[definition.fuzzySkin];
        }
        if (definition.overrideExtruder)
        {
            configMap["extruder"] = toString(definition.extruder);
        }
        if (definition.overrideEnableSupport)
        {
            configMap["enable_support"] = definition.enableSupport ? "1" : "0";
        }

        setAttribute(context, {
            "entities" : definition.parts,
            "name" : "orca_config",
            "attribute" : configMap
        });
${
  highlightModifiers
    ? `
        // Optional visual cue in Print_Prep so modifier/blocker volumes stay translucent
        if (definition.subtype == OrcaPartSubtype.MODIFIER_PART)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.95, 0.55, 0.12, 0.35)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.SUPPORT_BLOCKER)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.86, 0.22, 0.22, 0.30)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.SUPPORT_ENFORCER)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.16, 0.72, 0.42, 0.30)
            });
        }
        else if (definition.subtype == OrcaPartSubtype.NEGATIVE_PART)
        {
            setProperty(context, {
                "entities" : definition.parts,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.45, 0.45, 0.55, 0.30)
            });
        }`
    : ''
}
    });
`;
}
