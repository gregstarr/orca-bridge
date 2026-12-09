FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * PrintPlateArrange (Layer 1 Print Plate View Helper)
 * Orients selected solid bodies flat onto Z = 0 using an optional bottom face, packs
 * multiple parts neatly across your build plate without overlapping, and draws a
 * non-exported wire outline of your printer's bed footprint so you can check plate fit
 * right inside Onshape.
 */

export enum BedPreset
{
    annotation { "Name" : "Prusa MINI (180 x 180 mm)" }
    PRUSA_MINI,
    annotation { "Name" : "250 x 250 mm" }
    BED_250,
    annotation { "Name" : "256 x 256 mm" }
    BED_256,
    annotation { "Name" : "Custom" }
    CUSTOM
}

const BED_DIM_BOUNDS = {
    (millimeter) : [50, 180, 1000]
} as LengthBoundSpec;

const SPACING_BOUNDS = {
    (millimeter) : [0, 8, 100]
} as LengthBoundSpec;

annotation { "Feature Type Name" : "Print Plate Arrange" }
export const printPlateArrange = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Parts to place on plate", "Filter" : EntityType.BODY && BodyType.SOLID }
        definition.parts is Query;

        annotation { "Name" : "Orient flat by bottom face", "Default" : false }
        definition.orientByFace is boolean;
        if (definition.orientByFace)
        {
            annotation { "Name" : "Bottom face (maps to -Z)", "Filter" : EntityType.FACE, "MaxNumberOfPicks" : 1 }
            definition.bottomFace is Query;
        }

        annotation { "Name" : "Auto-pack parts in XY grid", "Default" : true }
        definition.autoPack is boolean;
        if (definition.autoPack)
        {
            annotation { "Name" : "Part spacing" }
            isLength(definition.spacing, SPACING_BOUNDS);
        }

        annotation { "Name" : "Build plate preset", "Default" : BedPreset.PRUSA_MINI }
        definition.bedPreset is BedPreset;
        if (definition.bedPreset == BedPreset.CUSTOM)
        {
            annotation { "Name" : "Bed Width (X)" }
            isLength(definition.bedWidth, BED_DIM_BOUNDS);

            annotation { "Name" : "Bed Depth (Y)" }
            isLength(definition.bedDepth, BED_DIM_BOUNDS);
        }

        annotation { "Name" : "Show build plate outline (wire)", "Default" : true }
        definition.showBedOutline is boolean;
    }
    {
        var bedW = 180 * millimeter;
        var bedD = 180 * millimeter;
        if (definition.bedPreset == BedPreset.BED_250)
        {
            bedW = 250 * millimeter;
            bedD = 250 * millimeter;
        }
        else if (definition.bedPreset == BedPreset.BED_256)
        {
            bedW = 256 * millimeter;
            bedD = 256 * millimeter;
        }
        else if (definition.bedPreset == BedPreset.CUSTOM)
        {
            bedW = definition.bedWidth;
            bedD = definition.bedDepth;
        }

        // 1. Optional rotation so the chosen bottom face lies flat against Z = 0 (normal -> -Z)
        if (definition.orientByFace && !isQueryEmpty(context, definition.bottomFace))
        {
            var facePlane = evFaceTangentPlane(context, {
                "face" : definition.bottomFace,
                "parameter" : vector(0.5, 0.5)
            });
            var zTarget = vector(0, 0, -1);
            var xCandidate = facePlane.x - dot(facePlane.x, zTarget) * zTarget;
            var xTarget = (norm(xCandidate) > 1e-4) ? normalize(xCandidate) : vector(1, 0, 0);
            var targetCS = coordSystem(facePlane.origin, xTarget, zTarget);
            var fromCS = coordSystem(facePlane.origin, facePlane.x, facePlane.normal);
            var rotXform = toWorld(targetCS) * fromWorld(fromCS);

            opTransform(context, id + "orientParts", {
                "bodies" : definition.parts,
                "transform" : rotXform
            });
        }

        var bodies = evaluateQuery(context, definition.parts);
        var spacing = definition.autoPack ? definition.spacing : 0 * millimeter;

        if (definition.autoPack && size(bodies) > 1)
        {
            // Shelf-pack bodies centered on the bed starting from (-bedW/2, -bedD/2)
            var margin = 5 * millimeter;
            var curX = -bedW / 2 + margin;
            var curY = -bedD / 2 + margin;
            var rowMaxY = 0 * millimeter;

            for (var i = 0; i < size(bodies); i += 1)
            {
                var body = bodies[i];
                var bb = evBox3d(context, { "topology" : body, "tight" : true });
                var w = bb.maxCorner[0] - bb.minCorner[0];
                var d = bb.maxCorner[1] - bb.minCorner[1];

                if (curX + w > bedW / 2 - margin && curX > -bedW / 2 + margin)
                {
                    curX = -bedW / 2 + margin;
                    curY = curY + rowMaxY + spacing;
                    rowMaxY = 0 * millimeter;
                }

                var dx = curX - bb.minCorner[0];
                var dy = curY - bb.minCorner[1];
                var dz = -bb.minCorner[2];

                opTransform(context, id + ("pack" ~ i), {
                    "bodies" : body,
                    "transform" : transform(vector(dx, dy, dz))
                });

                curX = curX + w + spacing;
                if (d > rowMaxY)
                {
                    rowMaxY = d;
                }
            }
        }
        else if (size(bodies) > 0)
        {
            // Keep relative assembly positions intact; ground & center the group onto Z = 0
            var groupBB = evBox3d(context, { "topology" : definition.parts, "tight" : true });
            var cx = (groupBB.minCorner[0] + groupBB.maxCorner[0]) / 2;
            var cy = (groupBB.minCorner[1] + groupBB.maxCorner[1]) / 2;
            var dz = -groupBB.minCorner[2];
            opTransform(context, id + "groundGroup", {
                "bodies" : definition.parts,
                "transform" : transform(vector(-cx, -cy, dz))
            });
        }

        // Check bed bounds and report helpful info
        if (size(bodies) > 0)
        {
            var finalBB = evBox3d(context, { "topology" : definition.parts, "tight" : true });
            var usedX = roundToPrecision((finalBB.maxCorner[0] - finalBB.minCorner[0]) / millimeter, 1);
            var usedY = roundToPrecision((finalBB.maxCorner[1] - finalBB.minCorner[1]) / millimeter, 1);
            var usedZ = roundToPrecision((finalBB.maxCorner[2] - finalBB.minCorner[2]) / millimeter, 1);
            var fits = (finalBB.maxCorner[0] <= bedW / 2 + 0.01 * millimeter) &&
                       (finalBB.minCorner[0] >= -bedW / 2 - 0.01 * millimeter) &&
                       (finalBB.maxCorner[1] <= bedD / 2 + 0.01 * millimeter) &&
                       (finalBB.minCorner[1] >= -bedD / 2 - 0.01 * millimeter);
            var status = fits ? "Fits bed" : "EXCEEDS BED";
            reportFeatureInfo(
                context,
                id,
                status ~ " — Footprint: " ~ usedX ~ " x " ~ usedY ~ " x " ~ usedZ ~ " mm"
            );
        }

        // 2. Draw non-exported build plate wire outline on Z = 0 (ignored by OrcaBridge STL export)
        if (definition.showBedOutline)
        {
            var hx = bedW / 2;
            var hy = bedD / 2;
            opPolyline(context, id + "bedOutline", {
                "points" : [
                    vector(-hx, -hy, 0 * millimeter),
                    vector(hx, -hy, 0 * millimeter),
                    vector(hx, hy, 0 * millimeter),
                    vector(-hx, hy, 0 * millimeter),
                    vector(-hx, -hy, 0 * millimeter)
                ]
            });
            // Front-edge direction tick (points toward front -Y of printer)
            var tick = 8 * millimeter;
            opPolyline(context, id + "bedFrontTick", {
                "points" : [
                    vector(-tick, -hy, 0 * millimeter),
                    vector(0 * millimeter, -hy - tick, 0 * millimeter),
                    vector(tick, -hy, 0 * millimeter)
                ]
            });
            var wires = qUnion([
                qCreatedBy(id + "bedOutline", EntityType.BODY),
                qCreatedBy(id + "bedFrontTick", EntityType.BODY)
            ]);
            setProperty(context, {
                "entities" : wires,
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.25, 0.65, 0.95, 1.0)
            });
        }
    });
