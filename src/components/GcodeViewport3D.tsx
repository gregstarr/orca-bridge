import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import {
  ChevronDown,
  ChevronUp,
  RotateCcw,
} from 'lucide-react';
import {
  FEATURE_COLORS,
  GcodeFeatureType,
  GcodeSegment,
  ParsedGcodeModel,
} from '../core/gcodeParser';
import { PrintPrepPart } from '../core/orcaSchema';

interface GcodeViewport3DProps {
  model: ParsedGcodeModel;
  parts: PrintPrepPart[];
  bedWidthMm: number;
  bedDepthMm: number;
  minLayer: number;
  maxLayer: number;
  showTravel: boolean;
  colorByFeature: boolean;
  showModifiers: boolean;
  onMinLayerChange: (layer: number) => void;
  onMaxLayerChange: (layer: number) => void;
  onToggleTravel: () => void;
  onToggleColorMode: () => void;
  onToggleModifiers: () => void;
}

type CameraPreset = 'iso' | 'top' | 'front';

function createBuildPlateTexture(widthMm: number, depthMm: number): THREE.CanvasTexture {
  const size = 1024;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d')!;

  // Textured PEI graphite surface with clear contrast against #11161d studio void
  ctx.fillStyle = '#1f2937';
  ctx.fillRect(0, 0, size, size);

  // Subtle PEI speckle texture
  ctx.fillStyle = 'rgba(255, 255, 255, 0.035)';
  for (let i = 0; i < 2200; i++) {
    const gx = (i * 73) % size;
    const gy = (i * 197 + Math.floor(i / 40) * 13) % size;
    ctx.fillRect(gx, gy, 2, 2);
  }

  // Minor 10mm grid
  const cols = Math.max(10, Math.round(widthMm / 10));
  const rows = Math.max(10, Math.round(depthMm / 10));
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.22)';
  ctx.lineWidth = 1;
  for (let c = 0; c <= cols; c++) {
    const x = (c / cols) * size;
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, size);
    ctx.stroke();
  }
  for (let r = 0; r <= rows; r++) {
    const y = (r / rows) * size;
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(size, y);
    ctx.stroke();
  }

  // Major 50mm grid
  ctx.strokeStyle = 'rgba(203, 213, 225, 0.45)';
  ctx.lineWidth = 2;
  for (let c = 0; c <= cols; c += 5) {
    const x = (c / cols) * size;
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, size);
    ctx.stroke();
  }
  for (let r = 0; r <= rows; r += 5) {
    const y = (r / rows) * size;
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(size, y);
    ctx.stroke();
  }

  // Crisp orange build-volume border + origin markings
  ctx.strokeStyle = 'rgba(249, 115, 22, 0.78)';
  ctx.lineWidth = 5;
  ctx.strokeRect(3, 3, size - 6, size - 6);

  ctx.fillStyle = 'rgba(226, 232, 240, 0.78)';
  ctx.font = '600 24px monospace';
  ctx.fillText('0,0', 18, size - 18);
  ctx.fillText(`${widthMm}×${depthMm} mm`, size - 196, size - 18);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

/**
 * Builds a single volumetric BufferGeometry of extruded 3D filament beads (top + 2 side walls)
 * with per-vertex colors and normals so toolpaths catch studio lighting in a single draw call.
 */
function buildVolumetricBeadGeometry(
  segments: GcodeSegment[],
  minLayer: number,
  maxLayer: number,
  cx: number,
  cy: number,
  colorByFeature: boolean,
): THREE.BufferGeometry | null {
  let count = 0;
  for (let i = 0; i < segments.length; i++) {
    const s = segments[i];
    if (s.type !== 'travel' && s.layer >= minLayer && s.layer <= maxLayer) {
      count++;
    }
  }
  if (count === 0) return null;

  // 3 quads per segment (top, left side, right side) = 6 triangles = 18 vertices
  const vertsPerSeg = 18;
  const positions = new Float32Array(count * vertsPerSeg * 3);
  const normals = new Float32Array(count * vertsPerSeg * 3);
  const colors = new Float32Array(count * vertsPerSeg * 3);

  const colorCache = new Map<GcodeFeatureType, THREE.Color>();
  for (const [key, hex] of Object.entries(FEATURE_COLORS)) {
    colorCache.set(key as GcodeFeatureType, new THREE.Color(hex));
  }
  const singleColor = new THREE.Color('#f97316');

  const halfW = 0.24; // ~0.48mm nozzle bead width
  const beadH = 0.34; // crisp visible layer line height
  let ptr = 0;

  const pushTri = (
    ax: number,
    ay: number,
    az: number,
    bx: number,
    by: number,
    bz: number,
    dx: number,
    dy: number,
    dz: number,
    nx: number,
    ny: number,
    nz: number,
    r: number,
    g: number,
    b: number,
  ) => {
    positions[ptr] = ax;
    positions[ptr + 1] = ay;
    positions[ptr + 2] = az;
    normals[ptr] = nx;
    normals[ptr + 1] = ny;
    normals[ptr + 2] = nz;
    colors[ptr] = r;
    colors[ptr + 1] = g;
    colors[ptr + 2] = b;

    positions[ptr + 3] = bx;
    positions[ptr + 4] = by;
    positions[ptr + 5] = bz;
    normals[ptr + 3] = nx;
    normals[ptr + 4] = ny;
    normals[ptr + 5] = nz;
    colors[ptr + 3] = r;
    colors[ptr + 4] = g;
    colors[ptr + 5] = b;

    positions[ptr + 6] = dx;
    positions[ptr + 7] = dy;
    positions[ptr + 8] = dz;
    normals[ptr + 6] = nx;
    normals[ptr + 7] = ny;
    normals[ptr + 8] = nz;
    colors[ptr + 6] = r;
    colors[ptr + 7] = g;
    colors[ptr + 8] = b;

    ptr += 9;
  };

  for (let i = 0; i < segments.length; i++) {
    const seg = segments[i];
    if (seg.type === 'travel' || seg.layer < minLayer || seg.layer > maxLayer) continue;

    // Three.js coords: X = gcodeX - cx, Y = gcodeZ, Z = -(gcodeY - cy)
    const x1 = seg.x1 - cx;
    const y1 = seg.z1;
    const z1 = -(seg.y1 - cy);
    const x2 = seg.x2 - cx;
    const y2 = seg.z2;
    const z2 = -(seg.y2 - cy);

    const vx = x2 - x1;
    const vz = z2 - z1;
    const len = Math.hypot(vx, vz);
    if (len < 0.001) continue;

    // Right-hand horizontal perpendicular in XZ plane
    const px = (-vz / len) * halfW;
    const pz = (vx / len) * halfW;
    const sideNx = -vz / len;
    const sideNz = vx / len;

    const col = colorByFeature ? colorCache.get(seg.type) ?? singleColor : singleColor;
    const r = col.r;
    const g = col.g;
    const b = col.b;

    const yBot1 = Math.max(0.02, y1 - beadH);
    const yBot2 = Math.max(0.02, y2 - beadH);

    // Top quad corners
    const tl1x = x1 - px;
    const tl1z = z1 - pz;
    const tr1x = x1 + px;
    const tr1z = z1 + pz;
    const tl2x = x2 - px;
    const tl2z = z2 - pz;
    const tr2x = x2 + px;
    const tr2z = z2 + pz;

    // Top surface (+Y normal)
    pushTri(tl1x, y1, tl1z, tr1x, y1, tr1z, tr2x, y2, tr2z, 0, 1, 0, r, g, b);
    pushTri(tl1x, y1, tl1z, tr2x, y2, tr2z, tl2x, y2, tl2z, 0, 1, 0, r, g, b);

    // Right wall (+side normal, slightly shaded for crisp layer-line definition)
    const sr = r * 0.86;
    const sg = g * 0.86;
    const sb = b * 0.86;
    pushTri(tr1x, y1, tr1z, tr1x, yBot1, tr1z, tr2x, yBot2, tr2z, sideNx, 0, sideNz, sr, sg, sb);
    pushTri(tr1x, y1, tr1z, tr2x, yBot2, tr2z, tr2x, y2, tr2z, sideNx, 0, sideNz, sr, sg, sb);

    // Left wall (-side normal)
    pushTri(
      tl1x,
      yBot1,
      tl1z,
      tl1x,
      y1,
      tl1z,
      tl2x,
      y2,
      tl2z,
      -sideNx,
      0,
      -sideNz,
      sr,
      sg,
      sb,
    );
    pushTri(
      tl1x,
      yBot1,
      tl1z,
      tl2x,
      y2,
      tl2z,
      tl2x,
      yBot2,
      tl2z,
      -sideNx,
      0,
      -sideNz,
      sr,
      sg,
      sb,
    );
  }

  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(positions.subarray(0, ptr), 3));
  geo.setAttribute('normal', new THREE.BufferAttribute(normals.subarray(0, ptr), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(colors.subarray(0, ptr), 3));
  geo.computeBoundingSphere();
  return geo;
}

export function GcodeViewport3D({
  model,
  parts,
  bedWidthMm,
  bedDepthMm,
  minLayer,
  maxLayer,
  showTravel,
  colorByFeature,
  showModifiers,
  onMinLayerChange,
  onMaxLayerChange,
  onToggleTravel,
  onToggleColorMode,
  onToggleModifiers,
}: GcodeViewport3DProps) {
  const mountRef = useRef<HTMLDivElement | null>(null);
  const [dockOpen, setDockOpen] = useState(true);
  const [contextLost, setContextLost] = useState(false);

  const sceneApiRef = useRef<{
    rebuildToolpaths: () => void;
    rebuildModifiers: () => void;
    setCameraPreset: (preset: CameraPreset) => void;
  } | null>(null);

  const latestPropsRef = useRef({
    model,
    parts,
    bedWidthMm,
    bedDepthMm,
    minLayer,
    maxLayer,
    showTravel,
    colorByFeature,
    showModifiers,
  });
  latestPropsRef.current = {
    model,
    parts,
    bedWidthMm,
    bedDepthMm,
    minLayer,
    maxLayer,
    showTravel,
    colorByFeature,
    showModifiers,
  };

  useEffect(() => {
    const container = mountRef.current;
    if (!container) return;

    const isSoftwareGl = (() => {
      const probe = document.createElement('canvas').getContext('webgl2');
      if (!probe) return true;
      const ext = probe.getExtension('WEBGL_debug_renderer_info');
      const param = ext ? ext.UNMASKED_RENDERER_WEBGL : probe.RENDERER;
      const gpu = String(probe.getParameter(param));
      probe.getExtension('WEBGL_lose_context')?.loseContext();
      return /SwiftShader|llvmpipe|softpipe|Software|Basic Render/i.test(gpu);
    })();

    const initW = Math.max(320, container.clientWidth);
    const initH = Math.max(300, container.clientHeight);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color('#11161d');
    scene.fog = new THREE.Fog('#11161d', 420, 820);

    const camera = new THREE.PerspectiveCamera(38, initW / initH, 0.5, 1800);

    const renderer = new THREE.WebGLRenderer({
      antialias: !isSoftwareGl,
      powerPreference: 'high-performance',
    });
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.15;
    renderer.setPixelRatio(isSoftwareGl ? 1 : Math.min(window.devicePixelRatio, 2));
    renderer.setSize(initW, initH);
    renderer.shadowMap.enabled = !isSoftwareGl;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    container.appendChild(renderer.domElement);

    const onContextLost = (e: Event) => {
      e.preventDefault();
      setContextLost(true);
    };
    const onContextRestored = () => {
      setContextLost(false);
      requestRender();
    };
    renderer.domElement.addEventListener('webglcontextlost', onContextLost);
    renderer.domElement.addEventListener('webglcontextrestored', onContextRestored);

    // Studio environment reflection
    const pmrem = new THREE.PMREMGenerator(renderer);
    const pmremRT = pmrem.fromScene(new RoomEnvironment(), 0.04);
    scene.environment = pmremRT.texture;
    pmrem.dispose();

    // Balanced warm key + cool hemisphere fill + rim backlight
    const hemiLight = new THREE.HemisphereLight('#dbeafe', '#1e293b', 0.95);
    scene.add(hemiLight);

    const keyLight = new THREE.DirectionalLight('#fff7ed', 1.65);
    keyLight.position.set(140, 210, 120);
    keyLight.castShadow = !isSoftwareGl;
    keyLight.shadow.mapSize.set(1024, 1024);
    keyLight.shadow.camera.left = -160;
    keyLight.shadow.camera.right = 160;
    keyLight.shadow.camera.top = 160;
    keyLight.shadow.camera.bottom = -160;
    keyLight.shadow.bias = -0.0005;
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight('#93c5fd', 0.8);
    rimLight.position.set(-140, 110, -130);
    scene.add(rimLight);

    // Composite 3D heated PEI build plate assembly (grounded at Y = 0)
    const bedGroup = new THREE.Group();
    const plateW = latestPropsRef.current.bedWidthMm;
    const plateD = latestPropsRef.current.bedDepthMm;

    // 1. Machined aluminum sub-plate
    const subPlateGeo = new THREE.BoxGeometry(plateW + 10, 4, plateD + 10);
    const subPlateMat = new THREE.MeshStandardMaterial({
      color: '#475569',
      metalness: 0.72,
      roughness: 0.34,
    });
    const subPlate = new THREE.Mesh(subPlateGeo, subPlateMat);
    subPlate.position.set(0, -2.8, 0);
    bedGroup.add(subPlate);

    // 2. Textured PEI spring-steel top sheet
    const bedTex = createBuildPlateTexture(plateW, plateD);
    bedTex.anisotropy = renderer.capabilities.getMaxAnisotropy();
    const peiGeo = new THREE.PlaneGeometry(plateW, plateD);
    const peiMat = new THREE.MeshStandardMaterial({
      map: bedTex,
      color: 0xffffff,
      roughness: 0.75,
      metalness: 0.12,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    });
    const peiMesh = new THREE.Mesh(peiGeo, peiMat);
    peiMesh.rotation.x = -Math.PI / 2;
    peiMesh.position.y = -0.12;
    peiMesh.receiveShadow = !isSoftwareGl;
    bedGroup.add(peiMesh);

    // 3. Front PEI alignment handle tab
    const tabGeo = new THREE.BoxGeometry(44, 1.5, 11);
    const tabMat = new THREE.MeshStandardMaterial({
      color: '#64748b',
      metalness: 0.45,
      roughness: 0.5,
    });
    const frontTab = new THREE.Mesh(tabGeo, tabMat);
    frontTab.position.set(0, -0.8, plateD / 2 + 6);
    bedGroup.add(frontTab);

    // 4. Corner magnetic leveling lugs
    const lugGeo = new THREE.CylinderGeometry(3.2, 3.2, 3.2, 16);
    const lugMat = new THREE.MeshStandardMaterial({
      color: '#94a3b8',
      metalness: 0.85,
      roughness: 0.25,
    });
    const lugOffsets: [number, number][] = [
      [-plateW / 2 - 2, -plateD / 2 - 2],
      [plateW / 2 + 2, -plateD / 2 - 2],
      [-plateW / 2 - 2, plateD / 2 + 2],
      [plateW / 2 + 2, plateD / 2 + 2],
    ];
    for (const [lx, lz] of lugOffsets) {
      const lug = new THREE.Mesh(lugGeo, lugMat);
      lug.position.set(lx, -1.5, lz);
      bedGroup.add(lug);
    }

    // 5. Origin axes indicator at front-left build-plate corner
    const axes = new THREE.AxesHelper(24);
    axes.position.set(-plateW / 2 + 3, 0.2, plateD / 2 - 3);
    bedGroup.add(axes);

    scene.add(bedGroup);

    const toolpathGroup = new THREE.Group();
    const modifierGroup = new THREE.Group();
    scene.add(toolpathGroup);
    scene.add(modifierGroup);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = !isSoftwareGl;
    controls.dampingFactor = 0.08;
    controls.maxPolarAngle = Math.PI * 0.49;
    controls.minDistance = 24;
    controls.maxDistance = 460;

    // On-demand render scheduler with deferred resize + bounded fenceSync poll
    let frameId = 0;
    let renderBusy = false;
    let renderDirty = false;
    let disposed = false;
    let pendingSize: { w: number; h: number } | null = null;

    const afterDraw = (cb: () => void) => {
      const gl = renderer.getContext() as WebGL2RenderingContext;
      const sync = gl.fenceSync ? gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0) : null;
      gl.flush();
      let polls = 0;
      const poll = () => {
        if (disposed) {
          if (sync) gl.deleteSync(sync);
          return;
        }
        polls += 1;
        const state = sync ? gl.getSyncParameter(sync, gl.SYNC_STATUS) : gl.SIGNALED;
        if (state === gl.UNSIGNALED && polls < 12) {
          frameId = window.setTimeout(poll, 5);
        } else {
          if (sync) gl.deleteSync(sync);
          frameId = window.setTimeout(cb, 80);
        }
      };
      frameId = window.setTimeout(poll, 5);
    };

    const requestRender = () => {
      if (disposed) return;
      if (renderBusy) {
        renderDirty = true;
        return;
      }
      renderBusy = true;
      frameId = requestAnimationFrame(() => {
        if (disposed) return;
        renderDirty = false;
        if (pendingSize) {
          const { w, h } = pendingSize;
          pendingSize = null;
          camera.aspect = w / h;
          camera.updateProjectionMatrix();
          renderer.setSize(w, h);
        }
        controls.update();
        renderer.render(scene, camera);
        const done = () => {
          renderBusy = false;
          if (renderDirty) requestRender();
        };
        if (isSoftwareGl) afterDraw(done);
        else done();
      });
    };

    controls.addEventListener('change', requestRender);

    const disposeGroupChildren = (group: THREE.Group) => {
      while (group.children.length > 0) {
        const child = group.children[0];
        group.remove(child);
        if (child instanceof THREE.Mesh || child instanceof THREE.LineSegments) {
          child.geometry.dispose();
          if (Array.isArray(child.material)) {
            child.material.forEach((m) => m.dispose());
          } else {
            child.material.dispose();
          }
        }
      }
    };

    const getCenterOffset = () => {
      const b = latestPropsRef.current.model.bounds;
      return {
        cx: (b.minX + b.maxX) / 2,
        cy: (b.minY + b.maxY) / 2,
      };
    };

    const rebuildToolpaths = () => {
      disposeGroupChildren(toolpathGroup);
      const { model: m, minLayer: lo, maxLayer: hi, showTravel: tr, colorByFeature: byFeat } =
        latestPropsRef.current;

      const { cx, cy } = getCenterOffset();

      // 1. Volumetric extruded filament bead mesh
      const beadGeo = buildVolumetricBeadGeometry(m.segments, lo, hi, cx, cy, byFeat);
      if (beadGeo) {
        const beadMat = new THREE.MeshStandardMaterial({
          vertexColors: true,
          roughness: 0.46,
          metalness: 0.08,
          side: THREE.DoubleSide,
        });
        const beadMesh = new THREE.Mesh(beadGeo, beadMat);
        beadMesh.castShadow = !isSoftwareGl;
        beadMesh.receiveShadow = !isSoftwareGl;
        toolpathGroup.add(beadMesh);
      }

      // 2. Optional non-extrusion travel moves
      if (tr) {
        const travelCoords: number[] = [];
        for (let i = 0; i < m.segments.length; i++) {
          const seg = m.segments[i];
          if (seg.type !== 'travel' || seg.layer < lo || seg.layer > hi) continue;
          travelCoords.push(
            seg.x1 - cx,
            seg.z1,
            -(seg.y1 - cy),
            seg.x2 - cx,
            seg.z2,
            -(seg.y2 - cy),
          );
        }
        if (travelCoords.length > 0) {
          const tGeo = new THREE.BufferGeometry();
          tGeo.setAttribute('position', new THREE.Float32BufferAttribute(travelCoords, 3));
          const tMat = new THREE.LineBasicMaterial({
            color: FEATURE_COLORS.travel,
            transparent: true,
            opacity: 0.42,
          });
          toolpathGroup.add(new THREE.LineSegments(tGeo, tMat));
        }
      }

      requestRender();
    };

    const rebuildModifiers = () => {
      disposeGroupChildren(modifierGroup);
      const { parts: activeParts, showModifiers: visible } = latestPropsRef.current;
      if (!visible) {
        requestRender();
        return;
      }

      for (const part of activeParts) {
        if (part.overrides.subtype === 'normal_part') continue;
        const [sx, sy, sz] = part.geometry.size;
        const [px, py, pz] = part.geometry.position;

        const geo =
          part.geometry.kind === 'cylinder'
            ? new THREE.CylinderGeometry(sx / 2, sx / 2, sz, 24)
            : new THREE.BoxGeometry(sx, sz, sy);

        const color =
          part.overrides.subtype === 'modifier_part'
            ? '#f59e0b'
            : part.overrides.subtype === 'support_blocker'
              ? '#ef4444'
              : part.overrides.subtype === 'support_enforcer'
                ? '#22c55e'
                : '#94a3b8';

        const fillMat = new THREE.MeshStandardMaterial({
          color,
          transparent: true,
          opacity: 0.16,
          depthWrite: false,
          roughness: 0.4,
        });
        const mesh = new THREE.Mesh(geo, fillMat);
        mesh.position.set(px, pz, -py);
        modifierGroup.add(mesh);

        const edgeGeo = new THREE.EdgesGeometry(geo, 18);
        const edgeMat = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.85 });
        const edges = new THREE.LineSegments(edgeGeo, edgeMat);
        edges.position.copy(mesh.position);
        modifierGroup.add(edges);
      }

      requestRender();
    };

    const setCameraPreset = (preset: CameraPreset) => {
      const b = latestPropsRef.current.model.bounds;
      const span = Math.max(b.maxX - b.minX, b.maxY - b.minY, 64);
      const midY = Math.max(5, (b.maxZ - b.minZ) * 0.45);
      controls.target.set(0, midY, 0);

      if (preset === 'top') {
        camera.position.set(0, span * 1.45, 0.01);
      } else if (preset === 'front') {
        camera.position.set(0, midY + 14, span * 1.38);
      } else {
        camera.position.set(span * 0.98, span * 0.82, span * 1.04);
      }
      controls.update();
      requestRender();
    };

    sceneApiRef.current = {
      rebuildToolpaths,
      rebuildModifiers,
      setCameraPreset,
    };

    rebuildToolpaths();
    rebuildModifiers();
    setCameraPreset('iso');

    const resizeObserver = new ResizeObserver(() => {
      if (disposed || !container) return;
      const w = Math.max(240, container.clientWidth);
      const h = Math.max(240, container.clientHeight);
      pendingSize = { w, h };
      requestRender();
    });
    resizeObserver.observe(container);

    return () => {
      disposed = true;
      cancelAnimationFrame(frameId);
      clearTimeout(frameId);
      resizeObserver.disconnect();
      controls.removeEventListener('change', requestRender);
      controls.dispose();
      renderer.domElement.removeEventListener('webglcontextlost', onContextLost);
      renderer.domElement.removeEventListener('webglcontextrestored', onContextRestored);
      disposeGroupChildren(toolpathGroup);
      disposeGroupChildren(modifierGroup);
      bedTex.dispose();
      subPlateGeo.dispose();
      subPlateMat.dispose();
      peiGeo.dispose();
      peiMat.dispose();
      tabGeo.dispose();
      tabMat.dispose();
      lugGeo.dispose();
      lugMat.dispose();
      pmremRT.dispose();
      renderer.dispose();
      if (renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement);
      }
      sceneApiRef.current = null;
    };
  }, []);

  useEffect(() => {
    sceneApiRef.current?.rebuildToolpaths();
  }, [model, minLayer, maxLayer, showTravel, colorByFeature]);

  useEffect(() => {
    sceneApiRef.current?.rebuildModifiers();
  }, [parts, showModifiers]);

  const totalLayers = Math.max(1, model.stats.totalLayers);
  const activeLayerObj = model.layers.find((l) => l.layer === maxLayer);
  const activeZ = activeLayerObj ? activeLayerObj.z.toFixed(2) : '0.00';

  return (
    <div
      className="relative flex-1 min-h-[460px] h-full w-full overflow-hidden bg-[#11161d]"
      data-testid="gcode-viewport"
      data-max-layer={maxLayer}
      data-min-layer={minLayer}
      data-total-layers={totalLayers}
    >
      {/* Isolated WebGL canvas mount */}
      <div ref={mountRef} className="absolute inset-0 w-full h-full" />

      {/* Minimal top-left layer elevation readout */}
      <div className="pointer-events-none absolute top-4 left-4 z-10 flex items-center gap-3 rounded-lg border border-slate-700/80 bg-[#0f172a]/92 px-3.5 py-2 text-xs text-slate-200">
        <span className="font-mono font-semibold text-orange-400 tabular-nums">
          L{minLayer}–{maxLayer} / {totalLayers}
        </span>
        <span className="text-slate-500" aria-hidden="true">
          ·
        </span>
        <span className="font-mono text-slate-300 tabular-nums">Z {activeZ} mm</span>
        <span className="text-slate-500" aria-hidden="true">
          ·
        </span>
        <span className="text-slate-400">
          {bedWidthMm}×{bedDepthMm} mm bed
        </span>
      </div>

      {contextLost && (
        <div className="absolute inset-0 z-20 flex items-center justify-center bg-[#11161d]/95 p-6 text-center">
          <div className="max-w-sm rounded-lg border border-slate-700 bg-slate-900 p-5 text-sm text-slate-200">
            WebGL context paused. Reload the viewer or switch tabs to restore 3D toolpaths.
          </div>
        </div>
      )}

      {/* Collapsible Unified Bottom Control Dock */}
      <div className="absolute bottom-4 left-1/2 z-10 flex w-[min(780px,94%)] -translate-x-1/2 flex-col items-center">
        <button
          type="button"
          onClick={() => setDockOpen((v) => !v)}
          className="mb-1.5 inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-[#0f172a]/95 px-3 py-1 text-xs font-medium text-slate-300 transition-colors hover:text-white focus-visible:outline-2 focus-visible:outline-orange-400 whitespace-nowrap"
        >
          {dockOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronUp className="h-3.5 w-3.5" />}
          {dockOpen ? 'Hide Controls' : 'Show Controls'}
        </button>

        {dockOpen && (
          <div className="w-full rounded-xl border border-slate-700/90 bg-[#0f172a]/95 px-4 py-3 text-slate-200 shadow-xl">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="flex flex-col gap-1 text-xs">
                <span className="flex items-center justify-between text-slate-300">
                  <span>Top Cut Layer</span>
                  <span className="font-mono text-orange-400 tabular-nums">
                    Layer {maxLayer} ({activeZ} mm)
                  </span>
                </span>
                <input
                  type="range"
                  aria-label="Top Cut Layer"
                  min={1}
                  max={totalLayers}
                  value={maxLayer}
                  onChange={(e) => {
                    const next = Number(e.target.value);
                    onMaxLayerChange(next);
                    if (next < minLayer) onMinLayerChange(next);
                  }}
                  className="cad-slider w-full"
                />
              </label>

              <label className="flex flex-col gap-1 text-xs">
                <span className="flex items-center justify-between text-slate-300">
                  <span>Bottom Start Layer</span>
                  <span className="font-mono text-slate-300 tabular-nums">Layer {minLayer}</span>
                </span>
                <input
                  type="range"
                  aria-label="Bottom Start Layer"
                  min={1}
                  max={totalLayers}
                  value={minLayer}
                  onChange={(e) => {
                    const next = Number(e.target.value);
                    onMinLayerChange(next);
                    if (next > maxLayer) onMaxLayerChange(next);
                  }}
                  className="cad-slider w-full"
                />
              </label>
            </div>

            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-slate-800 pt-2.5">
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={onToggleColorMode}
                  aria-pressed={colorByFeature}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                    colorByFeature
                      ? 'bg-orange-600 text-white'
                      : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  Feature Colors
                </button>
                <button
                  type="button"
                  onClick={onToggleTravel}
                  aria-pressed={showTravel}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                    showTravel
                      ? 'bg-slate-600 text-white'
                      : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  Travel Moves
                </button>
                <button
                  type="button"
                  onClick={onToggleModifiers}
                  aria-pressed={showModifiers}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
                    showModifiers
                      ? 'bg-amber-600 text-white'
                      : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                  }`}
                >
                  Modifier Volumes
                </button>
              </div>

              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => sceneApiRef.current?.setCameraPreset('iso')}
                  className="rounded-md bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-700 whitespace-nowrap"
                >
                  Iso
                </button>
                <button
                  type="button"
                  onClick={() => sceneApiRef.current?.setCameraPreset('top')}
                  className="rounded-md bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-700 whitespace-nowrap"
                >
                  Top XY
                </button>
                <button
                  type="button"
                  onClick={() => sceneApiRef.current?.setCameraPreset('front')}
                  className="rounded-md bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-700 whitespace-nowrap"
                >
                  Front XZ
                </button>
                <button
                  type="button"
                  aria-label="Reset Layer Range and Camera"
                  onClick={() => {
                    onMinLayerChange(1);
                    onMaxLayerChange(totalLayers);
                    sceneApiRef.current?.setCameraPreset('iso');
                  }}
                  className="inline-flex items-center justify-center rounded-md bg-slate-800 p-1.5 text-slate-300 transition-colors hover:bg-slate-700 hover:text-white"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
