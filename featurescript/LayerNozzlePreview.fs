FeatureScript 3132;
import(path : "onshape/std/common.fs", version : "3132.0");

/**
 * LayerNozzlePreview (Layer 1 Quick Layer & Nozzle Width Visualization)
 * Non-destructively previews FDM layer stair-stepping (horizontal Z-slice contour wires),
 * draws a 1x-4x nozzle line-width + layer-height reference gauge next to your part on Z=0,
 * highlights edges narrower than 1x nozzle (RED) or 2x line width (ORANGE) while editing,
 * and reports total layer count + exact layer numbers for any picked reference faces.
 *
 * All generated preview geometry consists of wire bodies, which OrcaBridge automatically
 * skips when exporting solid bodies to OrcaSlicer.
 */

const LAYER_H_BOUNDS = {
    (millimeter) : [0.05, 0.20, 1.0]
} as LengthBoundSpec;

const LINE_W_BOUNDS = {
    (millimeter) : [0.15, 0.42, 2.0]
} as LengthBoundSpec;

const NOZZLE_BOUNDS = {
    (millimeter) : [0.15, 0.40, 2.0]
} as LengthBoundSpec;

const Z_BAND_BOUNDS = {
    (millimeter) : [0.0, 0.0, 500.0]
} as LengthBoundSpec;

const Z_BAND_TOP_BOUNDS = {
    (millimeter) : [0.2, 10.0, 500.0]
} as LengthBoundSpec;

annotation { "Feature Type Name" : "Layer & Nozzle Preview" }
export const layerNozzlePreview = defineFeature(function(context is Context, id is Id, definition is map)
    precondition
    {
        annotation { "Name" : "Parts to inspect", "Filter" : EntityType.BODY && BodyType.SOLID }
        definition.parts is Query;

        annotation { "Name" : "Layer height" }
        isLength(definition.layerHeight, LAYER_H_BOUNDS);

        annotation { "Name" : "Line width (extrusion width)" }
        isLength(definition.lineWidth, LINE_W_BOUNDS);

        annotation { "Name" : "Nozzle diameter" }
        isLength(definition.nozzleDiameter, NOZZLE_BOUNDS);

        annotation { "Name" : "Show horizontal Z-layer contour lines", "Default" : true }
        definition.showLayerLines is boolean;
        if (definition.showLayerLines)
        {
            annotation { "Name" : "Show every N layers (1 = every layer)" }
            isInteger(definition.layerStride, { (unitless) : [1, 5, 50] } as IntegerBoundSpec);

            annotation { "Name" : "Limit to focused Z-band", "Default" : false }
            definition.useZBand is boolean;
            if (definition.useZBand)
            {
                annotation { "Name" : "Band bottom Z (above part min)" }
                isLength(definition.zBandMin, Z_BAND_BOUNDS);

                annotation { "Name" : "Band top Z (above part min)" }
                isLength(definition.zBandMax, Z_BAND_TOP_BOUNDS);
            }
        }

        annotation { "Name" : "Show 1x-4x nozzle width & layer gauge", "Default" : true }
        definition.showNozzleGauge is boolean;

        annotation { "Name" : "Highlight thin edges (< 2x line width) while editing", "Default" : true }
        definition.highlightThinEdges is boolean;

        annotation { "Name" : "Measure exact layer # of faces (optional)", "Filter" : EntityType.FACE }
        definition.measureFaces is Query;
    }
    {
        var bb = evBox3d(context, { "topology" : definition.parts, "tight" : true });
        var partMinZ = bb.minCorner[2];
        var partMaxZ = bb.maxCorner[2];
        var height = partMaxZ - partMinZ;
        var totalLayers = ceil(height / definition.layerHeight);

        // 1. Horizontal Z-layer contour wires (on temporary copy so real solids stay untouched)
        if (definition.showLayerLines && height > definition.layerHeight)
        {
            opPattern(context, id + "tempCopy", {
                "entities" : definition.parts,
                "transforms" : [identityTransform()],
                "instanceNames" : ["slice_copy"]
            });
            var copyBodies = qCreatedBy(id + "tempCopy", EntityType.BODY);
            var stepZ = definition.layerHeight * definition.layerStride;

            var startZ = definition.useZBand ? (partMinZ + definition.zBandMin) : (partMinZ + stepZ);
            var endZ = definition.useZBand ? (partMinZ + definition.zBandMax) : (partMaxZ - 0.01 * millimeter);
            if (startZ < partMinZ + 0.01 * millimeter)
            {
                startZ = partMinZ + definition.layerHeight;
            }
            if (endZ > partMaxZ - 0.01 * millimeter)
            {
                endZ = partMaxZ - 0.01 * millimeter;
            }

            var tempPlanes = [];
            var wireBodies = [];
            var maxSlices = 60;
            var sliceIdx = 0;
            var z = startZ;

            while (z <= endZ && sliceIdx < maxSlices)
            {
                var pId = id + ("zPlane" ~ sliceIdx);
                opPlane(context, pId, {
                    "plane" : plane(vector(0 * millimeter, 0 * millimeter, z), vector(0, 0, 1))
                });
                tempPlanes = append(tempPlanes, qCreatedBy(pId, EntityType.BODY));

                try silent
                {
                    var sId = id + ("zSplit" ~ sliceIdx);
                    opSplitFace(context, sId, {
                        "faceTargets" : qOwnedByBody(copyBodies, EntityType.FACE),
                        "faceTools" : qCreatedBy(pId, EntityType.FACE)
                    });
                    var newEdges = qCreatedBy(sId, EntityType.EDGE);
                    if (!isQueryEmpty(context, newEdges))
                    {
                        var wId = id + ("zWire" ~ sliceIdx);
                        opExtractWires(context, wId, {
                            "edges" : newEdges
                        });
                        wireBodies = append(wireBodies, qCreatedBy(wId, EntityType.BODY));
                    }
                }

                z = z + stepZ;
                sliceIdx += 1;
            }

            // Clean up temp copy & planes, leaving only persistent contour wires
            var cleanup = [copyBodies];
            if (size(tempPlanes) > 0)
            {
                cleanup = append(cleanup, qUnion(tempPlanes));
            }
            opDeleteBodies(context, id + "cleanupTemp", {
                "entities" : qUnion(cleanup)
            });

            if (size(wireBodies) > 0)
            {
                setProperty(context, {
                    "entities" : qUnion(wireBodies),
                    "propertyType" : PropertyType.APPEARANCE,
                    "value" : color(0.10, 0.78, 0.95, 1.0)
                });
            }
        }

        // 2. Persistent 1x-4x line-width & 5x layer-height scale gauge beside the part on Z = partMinZ
        if (definition.showNozzleGauge)
        {
            var gx = bb.maxCorner[0] + 8 * millimeter;
            var gy = bb.minCorner[1];
            var gz = partMinZ;
            var barLen = 15 * millimeter;
            var gaugeWires = [];

            // 1x, 2x, 3x, 4x extrusion line-width bars
            for (var n = 1; n <= 4; n += 1)
            {
                var w = n * definition.lineWidth;
                var bx = gx + (n - 1) * (definition.lineWidth * 6 + 2 * millimeter);
                var gId = id + ("nozzleBar" ~ n);
                opPolyline(context, gId, {
                    "points" : [
                        vector(bx, gy, gz),
                        vector(bx + w, gy, gz),
                        vector(bx + w, gy + barLen, gz),
                        vector(bx, gy + barLen, gz),
                        vector(bx, gy, gz)
                    ]
                });
                gaugeWires = append(gaugeWires, qCreatedBy(gId, EntityType.BODY));
            }

            // 5-layer vertical Z step ladder beside the bars
            var lx = gx;
            var ly = gy + barLen + 4 * millimeter;
            for (var l = 0; l <= 5; l += 1)
            {
                var lId = id + ("layerTick" ~ l);
                var lz = gz + l * definition.layerHeight;
                opPolyline(context, lId, {
                    "points" : [
                        vector(lx, ly, lz),
                        vector(lx + 8 * millimeter, ly, lz)
                    ]
                });
                gaugeWires = append(gaugeWires, qCreatedBy(lId, EntityType.BODY));
            }

            setProperty(context, {
                "entities" : qUnion(gaugeWires),
                "propertyType" : PropertyType.APPEARANCE,
                "value" : color(0.98, 0.55, 0.12, 1.0)
            });
        }

        // 3. Thin-edge nozzle width inspection (visible in RED/ORANGE while editing/inspecting)
        var belowNozzle = 0;
        var belowMinWall = 0;
        var minWall = 2 * definition.lineWidth;

        if (definition.highlightThinEdges)
        {
            var edges = evaluateQuery(context, qOwnedByBody(definition.parts, EntityType.EDGE));
            var edgeCap = min(size(edges), 400);
            for (var eIdx = 0; eIdx < edgeCap; eIdx += 1)
            {
                var edge = edges[eIdx];
                try silent
                {
                    var len = evLength(context, { "entities" : edge });
                    if (len < definition.nozzleDiameter)
                    {
                        addDebugEntities(context, edge, DebugColor.RED);
                        belowNozzle += 1;
                    }
                    else if (len < minWall)
                    {
                        addDebugEntities(context, edge, DebugColor.ORANGE);
                        belowMinWall += 1;
                    }
                }
            }
        }

        // 4. Optional exact layer index readout for picked faces (pause heights / bridge roofs)
        var faceReport = "";
        if (!isQueryEmpty(context, definition.measureFaces))
        {
            var mFaces = evaluateQuery(context, definition.measureFaces);
            var listText = "";
            for (var m = 0; m < size(mFaces); m += 1)
            {
                var fbb = evBox3d(context, { "topology" : mFaces[m], "tight" : true });
                var relZ = (fbb.minCorner[2] + fbb.maxCorner[2]) / 2 - partMinZ;
                var layerNum = round(relZ / definition.layerHeight);
                var zMm = roundToPrecision(relZ / millimeter, 2);
                if (m > 0)
                {
                    listText = listText ~ ", ";
                }
                listText = listText ~ "L" ~ layerNum ~ " (" ~ zMm ~ "mm)";
            }
            faceReport = " | Faces: " ~ listText;
        }

        var hMm = roundToPrecision(height / millimeter, 2);
        var thinStr = definition.highlightThinEdges
            ? (" | Thin edges: " ~ belowNozzle ~ " <nozzle (red), " ~ belowMinWall ~ " <2x line (orange)")
            : "";
        reportFeatureInfo(
            context,
            id,
            "Height: " ~ hMm ~ " mm (" ~ totalLayers ~ " layers @ " ~ roundToPrecision(definition.layerHeight / millimeter, 2) ~ "mm)" ~ thinStr ~ faceReport
        );
    });
