/**
 * Production 3D GPU-instanced WebGL Galaxy renderer (Three.js r186).
 *
 * Performance & architecture invariants:
 * - Single THREE.InstancedMesh for all nodes (shared SphereGeometry(1, 14, 10)
 *   + MeshLambertMaterial with per-instance colors updated in-place).
 * - Single THREE.LineSegments for all edges (vertexColors: true, transparent).
 * - Single optional highlight ring mesh and single batched orbital guide mesh.
 * - Total WebGL draw calls during active rotation: typically 2-4 (always <= 6).
 * - Default 30 FPS low-power cap (configurable 30/60), pixelRatio capped at 1.5,
 *   1000ms idle lease that cancels requestAnimationFrame when settled.
 * - Deterministic 3D orbital cluster layout (pure JS, no live force physics).
 *
 * Security invariants:
 * - Imports only local /vendor/three.module.js and ./v1-state.mjs.
 * - Zero dynamic code evaluation, zero DOM markup injection, zero runtime
 *   stylesheet injection, zero inline style attributes, zero window globals.
 */

import * as THREE from "/vendor/three.module.js";
import { sanitizeText } from "./v1-state.mjs";

const IDLE_LEASE_MS = 1000;
const MIN_CAMERA_RADIUS = 4;
const MAX_CAMERA_RADIUS = 160;
const MIN_CAMERA_PHI = 0.12;
const MAX_CAMERA_PHI = Math.PI - 0.12;
const DEFAULT_THETA = 0.48;
const DEFAULT_PHI = 1.08;
const DEFAULT_RADIUS = 42;
const DEFAULT_TARGET_Y = -1.5;
const CLICK_DRAG_THRESHOLD_PX = 5;
const FOCUS_TRANSITION_MS = 420;
const MAX_PIXEL_RATIO = 1.5;
const MAX_VISIBLE_LABELS = 20;
const LABEL_FONT = "500 12px system-ui, sans-serif";
const RTL_CHAR_RE = /[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]/;

const DIM_TARGET_HEX = 0x241f2d;
const EDGE_DEFAULT_HEX = 0xd4c3ec;
const EDGE_ACTIVE_HEX = 0x9ed5de;
const EDGE_DIM_HEX = 0x3b3447;
const HALO_SELECTED_HEX = 0xdbc8f6;
const HALO_PENDING_HEX = 0xd8ae66;
const HALO_HOVER_HEX = 0x9ed5de;

const CATEGORY_META = Object.freeze({
  workspace: Object.freeze({ color: 0xd4c3ec, radius: 1.35, orbit: 0, azimuth: 0, elevation: 0 }),
  project: Object.freeze({ color: 0x9ed5de, radius: 0.95, orbit: 8.6, azimuth: -Math.PI / 2, elevation: 0.16 }),
  repository: Object.freeze({ color: 0x7da6e8, radius: 0.78, orbit: 12.8, azimuth: -Math.PI / 10, elevation: -0.15 }),
  workflow: Object.freeze({ color: 0xd8ae66, radius: 0.74, orbit: 13.4, azimuth: Math.PI * 0.34, elevation: 0.2 }),
  memory: Object.freeze({ color: 0x84d3aa, radius: 0.62, orbit: 14.8, azimuth: Math.PI * 0.78, elevation: -0.18 }),
  skill: Object.freeze({ color: 0xe0a3c9, radius: 0.60, orbit: 14.0, azimuth: -Math.PI * 0.84, elevation: 0.12 }),
  job: Object.freeze({ color: 0xf0a36b, radius: 0.68, orbit: 15.6, azimuth: Math.PI * 0.12, elevation: -0.1 }),
  task: Object.freeze({ color: 0x7cd4c0, radius: 0.64, orbit: 16.4, azimuth: -Math.PI * 0.36, elevation: 0.14 }),
  report: Object.freeze({ color: 0x9aa8f5, radius: 0.62, orbit: 17.2, azimuth: Math.PI * 0.56, elevation: -0.14 }),
  conversation: Object.freeze({ color: 0xe8c56b, radius: 0.60, orbit: 18.0, azimuth: -Math.PI * 0.62, elevation: 0.08 }),
});

const FALLBACK_CATEGORY_META = Object.freeze({
  color: 0xbcb2c8,
  radius: 0.64,
  orbit: 16.0,
  azimuth: Math.PI * 0.55,
  elevation: 0.08,
});

const ORBIT_GUIDE_BASE_RADII = Object.freeze([8.6, 12.8, 14.8, 18.0]);
const ORBIT_GUIDE_SEGMENTS = 64;

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function hashString(input) {
  const str = String(input || "");
  let h = 2166136261;
  for (let i = 0; i < str.length; i += 1) {
    h ^= str.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function normalizeCategory(node) {
  const raw = node?.category || node?.kind || "memory";
  return String(raw).trim().toLowerCase() || "memory";
}

function categoryMetaFor(category) {
  if (Object.prototype.hasOwnProperty.call(CATEGORY_META, category)) {
    return CATEGORY_META[category];
  }
  const h = hashString(category);
  const azimuth = ((h % 3600) / 3600) * Math.PI * 2 - Math.PI;
  const elevation = (((h >>> 12) % 1000) / 1000 - 0.5) * 0.45;
  return {
    ...FALLBACK_CATEGORY_META,
    azimuth,
    elevation,
  };
}

function nextCapacity(needed, current) {
  const minCap = Math.max(16, needed);
  if (current >= minCap && current <= minCap * 4) return current;
  let cap = 16;
  while (cap < minCap) cap *= 2;
  return cap;
}

function easeOutCubic(t) {
  const inv = 1 - t;
  return 1 - inv * inv * inv;
}

function shortestAngleDelta(from, to) {
  let diff = (to - from) % (Math.PI * 2);
  if (diff > Math.PI) diff -= Math.PI * 2;
  if (diff < -Math.PI) diff += Math.PI * 2;
  return diff;
}

function sanitizeCameraState(cam, fallback) {
  if (!cam || typeof cam !== "object") return null;
  const theta = Number.isFinite(cam.theta) ? cam.theta : fallback.theta;
  const phi = Number.isFinite(cam.phi) ? clamp(cam.phi, MIN_CAMERA_PHI, MAX_CAMERA_PHI) : fallback.phi;
  const radius = Number.isFinite(cam.radius) ? clamp(cam.radius, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS) : fallback.radius;
  const srcTarget = cam.target && typeof cam.target === "object" ? cam.target : fallback.target;
  const x = Number.isFinite(srcTarget.x) ? srcTarget.x : fallback.target.x;
  const y = Number.isFinite(srcTarget.y) ? srcTarget.y : fallback.target.y;
  const z = Number.isFinite(srcTarget.z) ? srcTarget.z : fallback.target.z;
  return { theta, phi, radius, target: { x, y, z } };
}

/**
 * Compute deterministic 3D orbital cluster coordinates for Galaxy nodes & edges.
 * Pure function (no DOM, no randomness, no live physics).
 */
export function computeGalaxyLayout3D(nodes = [], edges = []) {
  const safeNodes = Array.isArray(nodes) ? nodes : [];
  const safeEdges = Array.isArray(edges) ? edges : [];
  const totalNodes = safeNodes.length;
  const buckets = new Map();

  for (const node of safeNodes) {
    if (!node || !node.id) continue;
    const category = normalizeCategory(node);
    if (!buckets.has(category)) buckets.set(category, []);
    buckets.get(category).push(node);
  }

  const globalSpread = 1 + Math.min(1.4, Math.max(0, totalNodes - 40) / 360);
  const densityRadiusScale = Math.max(0.55, 1 - Math.max(0, totalNodes - 80) / 1400);
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));

  const positions = new Map();
  const laidOutNodes = [];
  let maxDist = 14;

  const sortedCategories = [...buckets.keys()].sort((a, b) => a.localeCompare(b));
  for (const category of sortedCategories) {
    const items = buckets.get(category).slice().sort((a, b) => String(a.id).localeCompare(String(b.id)));
    const meta = categoryMetaFor(category);
    const count = items.length;

    if (category === "workspace") {
      const wsRing = count <= 1 ? 0 : 2.6 + Math.min(5.0, Math.sqrt(count) * 0.8);
      for (let i = 0; i < count; i += 1) {
        const node = items[i];
        const angle = (i / Math.max(count, 1)) * Math.PI * 2;
        const x = count === 1 ? 0 : Math.cos(angle) * wsRing;
        const z = count === 1 ? 0 : Math.sin(angle) * wsRing;
        const y = count === 1 ? 0 : Math.sin(angle * 2) * 0.45;
        const r = Math.max(0.45, meta.radius * densityRadiusScale);
        const placed = { ...node, category, x, y, z, r, colorHex: meta.color };
        positions.set(node.id, placed);
        laidOutNodes.push(placed);
        const d = Math.hypot(x, y, z) + r;
        if (d > maxDist) maxDist = d;
      }
      continue;
    }

    const orbitRadius = meta.orbit * globalSpread;
    const centerX = Math.cos(meta.azimuth) * orbitRadius;
    const centerZ = Math.sin(meta.azimuth) * orbitRadius;
    const centerY = Math.sin(meta.elevation) * orbitRadius * 0.65;
    const localSpread = count <= 1 ? 0 : Math.min(11.5, 1.85 + Math.sqrt(count) * 0.92);
    const hashPhase = ((hashString(category) % 1000) / 1000) * Math.PI * 2;

    for (let i = 0; i < count; i += 1) {
      const node = items[i];
      let x = centerX;
      let y = centerY;
      let z = centerZ;
      if (count > 1) {
        const frac = (i + 0.5) / count;
        const yNorm = 1 - 2 * frac;
        const ring = Math.sqrt(Math.max(0, 1 - yNorm * yNorm));
        const angle = i * goldenAngle + hashPhase;
        const shell = 0.42 + 0.58 * Math.sqrt((i + 1) / count);
        const jitter = (((hashString(node.id) % 200) / 200) - 0.5) * 0.35;
        x = centerX + Math.cos(angle) * ring * localSpread * shell + jitter;
        y = centerY + yNorm * localSpread * shell * 0.68 + jitter * 0.5;
        z = centerZ + Math.sin(angle) * ring * localSpread * shell - jitter;
      }
      const r = Math.max(0.35, meta.radius * densityRadiusScale);
      const placed = { ...node, category, x, y, z, r, colorHex: meta.color };
      positions.set(node.id, placed);
      laidOutNodes.push(placed);
      const d = Math.hypot(x, y, z) + r;
      if (d > maxDist) maxDist = d;
    }
  }

  const laidOutEdges = [];
  for (const edge of safeEdges) {
    if (!edge) continue;
    const a = positions.get(edge.from);
    const b = positions.get(edge.to);
    if (!a || !b) continue;
    laidOutEdges.push({
      ...edge,
      x1: a.x,
      y1: a.y,
      z1: a.z,
      x2: b.x,
      y2: b.y,
      z2: b.z,
    });
  }

  return {
    nodes: laidOutNodes,
    edges: laidOutEdges,
    boundsRadius: maxDist,
    guideScale: globalSpread,
  };
}

function buildOrbitGuideGeometry() {
  const ringCount = ORBIT_GUIDE_BASE_RADII.length;
  const totalVerts = ringCount * ORBIT_GUIDE_SEGMENTS * 2;
  const positions = new Float32Array(totalVerts * 3);
  let cursor = 0;

  for (const radius of ORBIT_GUIDE_BASE_RADII) {
    for (let s = 0; s < ORBIT_GUIDE_SEGMENTS; s += 1) {
      const a0 = (s / ORBIT_GUIDE_SEGMENTS) * Math.PI * 2;
      const a1 = ((s + 1) / ORBIT_GUIDE_SEGMENTS) * Math.PI * 2;
      positions[cursor] = Math.cos(a0) * radius;
      positions[cursor + 1] = 0;
      positions[cursor + 2] = Math.sin(a0) * radius;
      positions[cursor + 3] = Math.cos(a1) * radius;
      positions[cursor + 4] = 0;
      positions[cursor + 5] = Math.sin(a1) * radius;
      cursor += 6;
    }
  }

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  return geometry;
}

/**
 * Create and mount the GPU-instanced WebGL Galaxy stage inside `container`.
 */
export function createWebGLGalaxyStage(
  container,
  {
    onSelectNode = () => {},
    onHoverNode = () => {},
    onIdleChange = () => {},
    fpsCap: initialFpsCap = 30,
    nodeScale: initialNodeScale = 1,
    edgeOpacity: initialEdgeOpacity = 0.42,
    showEdges: initialShowEdges = true,
    reducedMotion: initialReducedMotion = false,
  } = {},
) {
  if (!container || typeof document === "undefined") {
    throw new Error("webgl_container_unavailable");
  }

  let renderer = null;
  let scene = null;
  let camera = null;
  let nodeGeometry = null;
  let nodeMaterial = null;
  let instancedMesh = null;
  let instancedCapacity = 0;
  let edgeGeometry = null;
  let edgeMaterial = null;
  let edgeLines = null;
  let edgeCapacity = 0;
  let guideGeometry = null;
  let guideMaterial = null;
  let guideLines = null;
  let haloGeometry = null;
  let haloMaterial = null;
  let haloMesh = null;
  let hoverHaloMaterial = null;
  let hoverHaloMesh = null;
  let raycaster = null;
  let resizeObserver = null;
  let canvas = null;
  let labelCanvas = null;
  let labelCtx = null;
  let labelCanvasWidth = 0;
  let labelCanvasHeight = 0;
  let labelCanvasDpr = 1;

  let disposed = false;
  let externallyPaused = false;
  let documentHidden = typeof document !== "undefined" ? Boolean(document.hidden) : false;
  let contextLost = false;
  let idle = false;
  let dirty = true;
  let rafId = null;
  let idleTimer = null;
  let lastRenderMs = 0;
  let lastDrawCalls = 0;
  let lastTriangles = 0;

  let fpsCap = initialFpsCap >= 45 ? 60 : 30;
  const displayOptions = {
    nodeScale: clamp(Number.isFinite(initialNodeScale) ? initialNodeScale : 1, 0.35, 2.5),
    edgeOpacity: clamp(Number.isFinite(initialEdgeOpacity) ? initialEdgeOpacity : 0.42, 0, 1),
    showEdges: initialShowEdges !== false,
    reducedMotion: Boolean(initialReducedMotion),
  };

  let layout = { nodes: [], edges: [], boundsRadius: 18, guideScale: 1 };
  let nodeById = new Map();
  let selectedNodeId = null;
  let hoveredNodeId = null;
  let connectedNodeIds = new Set();
  let activeNodeCount = 0;
  let activeEdgeCount = 0;

  const defaultCam = {
    theta: DEFAULT_THETA,
    phi: DEFAULT_PHI,
    radius: DEFAULT_RADIUS,
    target: { x: 0, y: DEFAULT_TARGET_Y, z: 0 },
  };
  const camState = {
    theta: DEFAULT_THETA,
    phi: DEFAULT_PHI,
    radius: DEFAULT_RADIUS,
    target: { x: 0, y: DEFAULT_TARGET_Y, z: 0 },
  };
  let transition = null;

  let dragging = false;
  let dragMode = "orbit"; // "orbit" | "pan"
  let dragMoved = false;
  let dragStart = { x: 0, y: 0, theta: 0, phi: 0, tx: 0, ty: 0, tz: 0 };

  const tempMatrix = new THREE.Matrix4();
  const tempPos = new THREE.Vector3();
  const tempQuat = new THREE.Quaternion();
  const tempScale = new THREE.Vector3();
  const tempColor = new THREE.Color();
  const dimColor = new THREE.Color(DIM_TARGET_HEX);
  const pendingTintColor = new THREE.Color(HALO_PENDING_HEX);
  const whiteColor = new THREE.Color(0xffffff);
  const edgeDefaultColor = new THREE.Color(EDGE_DEFAULT_HEX);
  const edgeActiveColor = new THREE.Color(EDGE_ACTIVE_HEX);
  const edgeDimColor = new THREE.Color(EDGE_DIM_HEX);
  const pointerNdc = new THREE.Vector2();
  const panRight = new THREE.Vector3();
  const panUp = new THREE.Vector3();
  const panForward = new THREE.Vector3();
  const worldUp = new THREE.Vector3(0, 1, 0);

  const listenerCleanups = [];
  function addManagedListener(target, type, handler, options) {
    if (!target || typeof target.addEventListener !== "function") return;
    target.addEventListener(type, handler, options);
    listenerCleanups.push(() => {
      target.removeEventListener(type, handler, options);
    });
  }

  function isEffectivelyPaused() {
    return externallyPaused || documentHidden || contextLost;
  }

  function getContainerSize() {
    const w = Math.max(1, Math.round(container.clientWidth || container.offsetWidth || 900));
    const h = Math.max(1, Math.round(container.clientHeight || container.offsetHeight || 640));
    return { width: w, height: h };
  }

  function applyCamera() {
    if (!camera) return;
    const sinPhi = Math.sin(camState.phi);
    const x = camState.target.x + camState.radius * sinPhi * Math.sin(camState.theta);
    const y = camState.target.y + camState.radius * Math.cos(camState.phi);
    const z = camState.target.z + camState.radius * sinPhi * Math.cos(camState.theta);
    camera.position.set(x, y, z);
    camera.lookAt(camState.target.x, camState.target.y, camState.target.z);
    if (haloMesh && haloMesh.visible) {
      haloMesh.quaternion.copy(camera.quaternion);
    }
    if (hoverHaloMesh && hoverHaloMesh.visible) {
      hoverHaloMesh.quaternion.copy(camera.quaternion);
    }
  }

  function updateHaloVisual() {
    if (!haloMesh || !haloMaterial || !camera) return;
    const targetId = selectedNodeId || hoveredNodeId;
    const node = targetId ? nodeById.get(targetId) : null;
    if (!node) {
      haloMesh.visible = false;
    } else {
      const isSelected = node.id === selectedNodeId;
      const hex = node.hasPendingApproval
        ? HALO_PENDING_HEX
        : isSelected
          ? HALO_SELECTED_HEX
          : HALO_HOVER_HEX;
      haloMaterial.color.setHex(hex);
      haloMaterial.opacity = isSelected ? 0.92 : 0.72;
      const s = node.r * displayOptions.nodeScale;
      haloMesh.position.set(node.x, node.y, node.z);
      haloMesh.scale.set(s, s, s);
      haloMesh.quaternion.copy(camera.quaternion);
      haloMesh.visible = true;
    }

    if (hoverHaloMesh && hoverHaloMaterial) {
      const hoverNode = selectedNodeId && hoveredNodeId && hoveredNodeId !== selectedNodeId
        ? nodeById.get(hoveredNodeId)
        : null;
      if (!hoverNode) {
        hoverHaloMesh.visible = false;
      } else {
        hoverHaloMaterial.color.setHex(hoverNode.hasPendingApproval ? HALO_PENDING_HEX : HALO_HOVER_HEX);
        hoverHaloMaterial.opacity = 0.65;
        const hs = hoverNode.r * displayOptions.nodeScale;
        hoverHaloMesh.position.set(hoverNode.x, hoverNode.y, hoverNode.z);
        hoverHaloMesh.scale.set(hs, hs, hs);
        hoverHaloMesh.quaternion.copy(camera.quaternion);
        hoverHaloMesh.visible = true;
      }
    }
  }

  function ensureInstancedMesh(needed) {
    const targetCap = nextCapacity(needed, instancedCapacity);
    if (instancedMesh && targetCap === instancedCapacity) return;
    if (instancedMesh) {
      scene.remove(instancedMesh);
      instancedMesh.dispose();
      instancedMesh = null;
    }
    instancedCapacity = targetCap;
    instancedMesh = new THREE.InstancedMesh(nodeGeometry, nodeMaterial, instancedCapacity);
    instancedMesh.frustumCulled = false;
    instancedMesh.count = 0;
    // Initialize instanceColor buffer upfront so material shader compiles once.
    tempColor.setHex(0xffffff);
    for (let i = 0; i < instancedCapacity; i += 1) {
      instancedMesh.setColorAt(i, tempColor);
    }
    if (instancedMesh.instanceColor) instancedMesh.instanceColor.needsUpdate = true;
    nodeMaterial.needsUpdate = true;
    scene.add(instancedMesh);
  }

  function ensureEdgeLines(needed) {
    const targetCap = nextCapacity(needed, edgeCapacity);
    if (edgeLines && targetCap === edgeCapacity) return;
    if (edgeLines) {
      scene.remove(edgeLines);
      edgeGeometry.dispose();
      edgeLines = null;
    }
    edgeCapacity = targetCap;
    edgeGeometry = new THREE.BufferGeometry();
    const posAttr = new THREE.BufferAttribute(new Float32Array(edgeCapacity * 6), 3);
    const colAttr = new THREE.BufferAttribute(new Float32Array(edgeCapacity * 6), 3);
    posAttr.setUsage(THREE.DynamicDrawUsage);
    colAttr.setUsage(THREE.DynamicDrawUsage);
    edgeGeometry.setAttribute("position", posAttr);
    edgeGeometry.setAttribute("color", colAttr);
    edgeGeometry.setDrawRange(0, 0);
    edgeLines = new THREE.LineSegments(edgeGeometry, edgeMaterial);
    edgeLines.frustumCulled = false;
    scene.add(edgeLines);
  }

  function rebuildConnectedSet() {
    connectedNodeIds = new Set();
    const focusId = selectedNodeId || hoveredNodeId;
    if (!focusId) return;
    connectedNodeIds.add(focusId);
    for (const edge of layout.edges) {
      if (edge.from === focusId) connectedNodeIds.add(edge.to);
      else if (edge.to === focusId) connectedNodeIds.add(edge.from);
    }
  }

  function syncNodesBuffer() {
    const nodes = layout.nodes;
    activeNodeCount = nodes.length;
    if (activeNodeCount === 0) {
      if (instancedMesh) {
        instancedMesh.count = 0;
        instancedMesh.visible = false;
      }
      return;
    }

    ensureInstancedMesh(activeNodeCount);
    const focusId = selectedNodeId || hoveredNodeId;
    const hasFocus = Boolean(focusId && nodeById.has(focusId));

    for (let i = 0; i < activeNodeCount; i += 1) {
      const node = nodes[i];
      const isFocused = node.id === focusId;
      const isNeighbor = hasFocus && connectedNodeIds.has(node.id);
      const dimmed = hasFocus && !isNeighbor;
      const emphasisScale = isFocused ? 1.24 : dimmed ? 0.84 : 1.0;
      const r = node.r * displayOptions.nodeScale * emphasisScale;

      tempPos.set(node.x, node.y, node.z);
      tempScale.set(r, r, r);
      tempMatrix.compose(tempPos, tempQuat, tempScale);
      instancedMesh.setMatrixAt(i, tempMatrix);

      tempColor.setHex(node.colorHex);
      if (node.hasPendingApproval) {
        tempColor.lerp(pendingTintColor, 0.35);
      }
      if (dimmed) {
        tempColor.lerp(dimColor, 0.72);
      } else if (isFocused) {
        tempColor.lerp(whiteColor, 0.2);
      }
      instancedMesh.setColorAt(i, tempColor);
    }

    instancedMesh.count = activeNodeCount;
    instancedMesh.visible = true;
    instancedMesh.instanceMatrix.needsUpdate = true;
    if (instancedMesh.instanceColor) instancedMesh.instanceColor.needsUpdate = true;
    instancedMesh.computeBoundingSphere();
  }

  function syncEdgesBuffer() {
    const edges = layout.edges;
    activeEdgeCount = edges.length;
    edgeMaterial.opacity = displayOptions.edgeOpacity;

    if (activeEdgeCount === 0 || !displayOptions.showEdges) {
      if (edgeLines) {
        edgeGeometry.setDrawRange(0, 0);
        edgeLines.visible = false;
      }
      return;
    }

    ensureEdgeLines(activeEdgeCount);
    const posAttr = edgeGeometry.getAttribute("position");
    const colAttr = edgeGeometry.getAttribute("color");
    const posArr = posAttr.array;
    const colArr = colAttr.array;
    const focusId = selectedNodeId || hoveredNodeId;
    const hasFocus = Boolean(focusId && nodeById.has(focusId));

    for (let i = 0; i < activeEdgeCount; i += 1) {
      const edge = edges[i];
      const base = i * 6;
      posArr[base] = edge.x1;
      posArr[base + 1] = edge.y1;
      posArr[base + 2] = edge.z1;
      posArr[base + 3] = edge.x2;
      posArr[base + 4] = edge.y2;
      posArr[base + 5] = edge.z2;

      const isActive = hasFocus && (edge.from === focusId || edge.to === focusId);
      const color = isActive ? edgeActiveColor : hasFocus ? edgeDimColor : edgeDefaultColor;
      colArr[base] = color.r;
      colArr[base + 1] = color.g;
      colArr[base + 2] = color.b;
      colArr[base + 3] = color.r;
      colArr[base + 4] = color.g;
      colArr[base + 5] = color.b;
    }

    posAttr.needsUpdate = true;
    colAttr.needsUpdate = true;
    edgeGeometry.setDrawRange(0, activeEdgeCount * 2);
    edgeLines.visible = true;
  }

  function sizeLabelCanvas(width, height, dpr) {
    if (!labelCanvas) return;
    labelCanvasWidth = width;
    labelCanvasHeight = height;
    labelCanvasDpr = dpr;
    const pxW = Math.max(1, Math.round(width * dpr));
    const pxH = Math.max(1, Math.round(height * dpr));
    if (labelCanvas.width !== pxW) labelCanvas.width = pxW;
    if (labelCanvas.height !== pxH) labelCanvas.height = pxH;
  }

  function traceRoundedRect(ctx, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + w - radius, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
    ctx.lineTo(x + w, y + h - radius);
    ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
    ctx.lineTo(x + radius, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
  }

  function labelPriorityTier(node, hasFocus) {
    if (node.id === selectedNodeId || node.id === hoveredNodeId) return 0;
    if (node.category === "workspace") return 1;
    if (node.category === "project") return 2;
    if (node.category === "repository") return 3;
    if (hasFocus && connectedNodeIds.has(node.id)) return 4;
    return 5;
  }

  function rectsOverlap(a, b, padX = 4, padY = 3) {
    return (
      a.left - padX < b.right + padX
      && a.right + padX > b.left - padX
      && a.top - padY < b.bottom + padY
      && a.bottom + padY > b.top - padY
    );
  }

  function renderLabels() {
    if (!labelCtx || !camera || labelCanvasWidth <= 0 || labelCanvasHeight <= 0) return;
    const ctx = labelCtx;
    ctx.setTransform(labelCanvasDpr, 0, 0, labelCanvasDpr, 0, 0);
    ctx.clearRect(0, 0, labelCanvasWidth, labelCanvasHeight);
    if (activeNodeCount === 0) return;

    const focusId = selectedNodeId || hoveredNodeId;
    const hasFocus = Boolean(focusId && nodeById.has(focusId));
    const tanHalfFov = Math.tan((camera.fov * Math.PI) / 360);
    const candidates = [];

    for (let i = 0; i < layout.nodes.length; i += 1) {
      const node = layout.nodes[i];
      const isForced = node.id === selectedNodeId || node.id === hoveredNodeId;
      tempPos.set(node.x, node.y, node.z);
      const dist = camera.position.distanceTo(tempPos);
      tempPos.project(camera);
      if (
        !Number.isFinite(tempPos.x)
        || !Number.isFinite(tempPos.y)
        || !Number.isFinite(tempPos.z)
        || tempPos.z < -1
        || tempPos.z > 1
      ) {
        continue;
      }
      const sx = (tempPos.x * 0.5 + 0.5) * labelCanvasWidth;
      const sy = (-tempPos.y * 0.5 + 0.5) * labelCanvasHeight;
      if (
        !isForced
        && (sx < -80 || sx > labelCanvasWidth + 80 || sy < -32 || sy > labelCanvasHeight + 32)
      ) {
        continue;
      }
      const halfWorldH = Math.max(0.001, tanHalfFov * dist);
      const emphasisScale = node.id === focusId ? 1.24 : hasFocus && !connectedNodeIds.has(node.id) ? 0.84 : 1.0;
      const screenRadius = clamp(
        ((node.r * displayOptions.nodeScale * emphasisScale) / halfWorldH) * (labelCanvasHeight * 0.5),
        5,
        42,
      );
      candidates.push({
        node,
        sx,
        sy,
        ndcZ: tempPos.z,
        screenRadius,
        tier: labelPriorityTier(node, hasFocus),
        isSelected: node.id === selectedNodeId,
        isHovered: node.id === hoveredNodeId,
      });
    }

    if (candidates.length === 0) return;
    candidates.sort((a, b) => a.tier - b.tier || a.ndcZ - b.ndcZ);

    ctx.font = LABEL_FONT;
    ctx.textBaseline = "middle";
    ctx.textAlign = "center";

    const placedRects = [];
    let drawnCount = 0;
    const pillHeight = 22;
    const padX = 9;
    const dotSize = 5;
    const dotGap = 6;
    const pillRadius = 11;

    for (let i = 0; i < candidates.length; i += 1) {
      const item = candidates[i];
      const isForced = item.isSelected || item.isHovered;
      if (!isForced && drawnCount >= MAX_VISIBLE_LABELS) break;

      const rawLabel = sanitizeText(item.node.label || item.node.id, 60);
      if (!rawLabel) continue;
      const displayLabel = rawLabel.length > 26 ? `${rawLabel.slice(0, 25)}…` : rawLabel;
      const isRtl = RTL_CHAR_RE.test(displayLabel);

      if ("direction" in ctx) {
        ctx.direction = isRtl ? "rtl" : "ltr";
      }

      const textWidth = ctx.measureText(displayLabel).width;
      const pillWidth = Math.ceil(textWidth + padX * 2 + dotSize + dotGap);
      const rawLeft = item.sx - pillWidth / 2;
      const left = clamp(rawLeft, 6, Math.max(6, labelCanvasWidth - pillWidth - 6));
      let top = item.sy + item.screenRadius + 6;
      if (top + pillHeight > labelCanvasHeight - 6) {
        top = item.sy - item.screenRadius - pillHeight - 6;
      }
      top = clamp(top, 6, Math.max(6, labelCanvasHeight - pillHeight - 6));

      const rect = { left, top, right: left + pillWidth, bottom: top + pillHeight };
      if (!isForced) {
        let collides = false;
        for (let j = 0; j < placedRects.length; j += 1) {
          if (rectsOverlap(rect, placedRects[j])) {
            collides = true;
            break;
          }
        }
        if (collides) continue;
      }

      placedRects.push(rect);
      drawnCount += 1;

      const centerY = top + pillHeight / 2;
      const isDimmed = hasFocus && !connectedNodeIds.has(item.node.id) && !isForced;
      ctx.globalAlpha = isDimmed ? 0.56 : 1;

      traceRoundedRect(ctx, left, top, pillWidth, pillHeight, pillRadius);
      ctx.fillStyle = isForced ? "rgba(38, 32, 48, 0.94)" : "rgba(21, 20, 26, 0.8)";
      ctx.fill();
      ctx.lineWidth = isForced ? 1.25 : 1;
      ctx.strokeStyle = item.isSelected
        ? "rgba(219, 200, 246, 0.92)"
        : item.isHovered
          ? "rgba(158, 213, 222, 0.88)"
          : item.node.hasPendingApproval
            ? "rgba(216, 174, 102, 0.72)"
            : "rgba(255, 255, 255, 0.16)";
      ctx.stroke();

      const dotHex = `#${item.node.colorHex.toString(16).padStart(6, "0")}`;
      const dotX = isRtl ? left + pillWidth - padX - dotSize / 2 : left + padX + dotSize / 2;
      ctx.beginPath();
      ctx.arc(dotX, centerY, dotSize / 2, 0, Math.PI * 2);
      ctx.fillStyle = dotHex;
      ctx.fill();

      const textX = isRtl
        ? left + (pillWidth - dotSize - dotGap) / 2
        : left + dotSize + dotGap + (pillWidth - dotSize - dotGap) / 2;
      ctx.fillStyle = isForced ? "#f8f5fc" : "#e6dfed";
      ctx.fillText(displayLabel, textX, centerY + 0.5);
    }

    ctx.globalAlpha = 1;
    if ("direction" in ctx) ctx.direction = "ltr";
  }

  function renderFrame() {
    if (disposed || isEffectivelyPaused() || !renderer || !scene || !camera) return;
    applyCamera();
    updateHaloVisual();
    renderer.render(scene, camera);
    renderLabels();
    lastDrawCalls = renderer.info.render.calls;
    lastTriangles = renderer.info.render.triangles;
    dirty = false;
  }

  function stopLoop() {
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  }

  function enterIdle() {
    if (disposed || idle) return;
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    idle = true;
    onIdleChange(true);
  }

  function scheduleTick() {
    if (disposed || isEffectivelyPaused() || idle || rafId !== null) return;
    rafId = requestAnimationFrame(tick);
  }

  function tick(now) {
    rafId = null;
    if (disposed || isEffectivelyPaused() || idle) return;

    const minFrameMs = fpsCap >= 60 ? 1000 / 60 - 1 : 1000 / 30 - 1;
    const elapsed = lastRenderMs === 0 ? minFrameMs : now - lastRenderMs;

    if (elapsed >= minFrameMs) {
      if (transition) {
        const rawT = (now - transition.startMs) / transition.durationMs;
        const t = clamp(rawT, 0, 1);
        const e = easeOutCubic(t);
        camState.theta = transition.from.theta + transition.deltaTheta * e;
        camState.phi = clamp(
          transition.from.phi + (transition.to.phi - transition.from.phi) * e,
          MIN_CAMERA_PHI,
          MAX_CAMERA_PHI,
        );
        camState.radius = clamp(
          transition.from.radius + (transition.to.radius - transition.from.radius) * e,
          MIN_CAMERA_RADIUS,
          MAX_CAMERA_RADIUS,
        );
        camState.target.x = transition.from.target.x + (transition.to.target.x - transition.from.target.x) * e;
        camState.target.y = transition.from.target.y + (transition.to.target.y - transition.from.target.y) * e;
        camState.target.z = transition.from.target.z + (transition.to.target.z - transition.from.target.z) * e;
        dirty = true;
        if (t >= 1) transition = null;
      }

      if (dirty) {
        renderFrame();
        lastRenderMs = now;
      }
    }

    if (transition || dragging || dirty) {
      scheduleTick();
    }
  }

  function renewIdleLease() {
    if (disposed || isEffectivelyPaused()) return;
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
    if (idle) {
      idle = false;
      onIdleChange(false);
    }
    dirty = true;
    scheduleTick();
    idleTimer = setTimeout(() => {
      idleTimer = null;
      if (disposed || isEffectivelyPaused()) return;
      if (transition || dragging) {
        renewIdleLease();
        return;
      }
      enterIdle();
    }, IDLE_LEASE_MS);
  }

  function startTransition(targetCam, durationMs = FOCUS_TRANSITION_MS) {
    const dest = sanitizeCameraState(targetCam, camState);
    if (!dest) return;
    if (displayOptions.reducedMotion || durationMs <= 0) {
      transition = null;
      camState.theta = dest.theta;
      camState.phi = dest.phi;
      camState.radius = dest.radius;
      camState.target.x = dest.target.x;
      camState.target.y = dest.target.y;
      camState.target.z = dest.target.z;
      dirty = true;
      renderFrame();
      renewIdleLease();
      return;
    }
    transition = {
      startMs: performance.now(),
      durationMs,
      from: {
        theta: camState.theta,
        phi: camState.phi,
        radius: camState.radius,
        target: { ...camState.target },
      },
      to: dest,
      deltaTheta: shortestAngleDelta(camState.theta, dest.theta),
    };
    renewIdleLease();
  }

  function pickNodeAtEvent(event) {
    if (!instancedMesh || activeNodeCount === 0 || !canvas || !camera || !raycaster) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    pointerNdc.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    pointerNdc.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(pointerNdc, camera);
    const hits = raycaster.intersectObject(instancedMesh, false);
    if (!hits.length) return null;
    const idx = hits[0].instanceId;
    if (typeof idx !== "number" || idx < 0 || idx >= layout.nodes.length) return null;
    return layout.nodes[idx];
  }

  function setHoveredNode(nextNode, event) {
    const nextId = nextNode ? nextNode.id : null;
    if (nextId === hoveredNodeId) return;
    hoveredNodeId = nextId;
    canvas.classList.toggle("is-hovering-node", Boolean(nextNode));
    if (!selectedNodeId) {
      rebuildConnectedSet();
      syncNodesBuffer();
      syncEdgesBuffer();
      dirty = true;
    } else {
      updateHaloVisual();
      dirty = true;
    }
    if (nextNode) {
      onHoverNode(
        {
          ...nextNode,
          label: sanitizeText(nextNode.label, 80),
          subtitle: sanitizeText(nextNode.subtitle || "", 120),
        },
        event ? { clientX: event.clientX, clientY: event.clientY } : null,
      );
    } else {
      onHoverNode(null, null);
    }
  }

  function handleResize() {
    if (disposed || !renderer || !camera) return;
    const { width, height } = getContainerSize();
    const dpr = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    renderer.setPixelRatio(dpr);
    renderer.setSize(width, height, false);
    sizeLabelCanvas(width, height, dpr);
    dirty = true;
    if (!isEffectivelyPaused()) {
      renderFrame();
      renewIdleLease();
    }
  }

  function init() {
    const { width, height } = getContainerSize();
    const dpr = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);

    renderer = new THREE.WebGLRenderer({
      antialias: true,
      alpha: true,
      powerPreference: "low-power",
    });
    renderer.setPixelRatio(dpr);
    renderer.setSize(width, height, false);
    renderer.setClearColor(0x000000, 0);

    canvas = renderer.domElement;
    canvas.setAttribute("class", "galaxy-webgl-canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("tabindex", "0");
    canvas.setAttribute("aria-label", "Interactive 3D Jarvis Knowledge Galaxy");

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(46, width / height, 0.25, 420);
    raycaster = new THREE.Raycaster();

    const hemiLight = new THREE.HemisphereLight(0xf3eff6, 0x2a2335, 1.05);
    const keyLight = new THREE.DirectionalLight(0xffffff, 1.2);
    keyLight.position.set(22, 30, 26);
    const rimLight = new THREE.DirectionalLight(0x9ed5de, 0.48);
    rimLight.position.set(-22, -12, -20);
    scene.add(hemiLight, keyLight, rimLight);

    nodeGeometry = new THREE.SphereGeometry(1, 14, 10);
    nodeMaterial = new THREE.MeshLambertMaterial({ color: 0xffffff });

    edgeMaterial = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: displayOptions.edgeOpacity,
      depthWrite: false,
    });

    guideGeometry = buildOrbitGuideGeometry();
    guideMaterial = new THREE.LineBasicMaterial({
      color: 0x9882a8,
      transparent: true,
      opacity: 0.14,
      depthWrite: false,
    });
    guideLines = new THREE.LineSegments(guideGeometry, guideMaterial);
    guideLines.frustumCulled = false;
    scene.add(guideLines);

    haloGeometry = new THREE.RingGeometry(1.38, 1.62, 28);
    haloMaterial = new THREE.MeshBasicMaterial({
      color: HALO_SELECTED_HEX,
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.9,
      depthWrite: false,
    });
    haloMesh = new THREE.Mesh(haloGeometry, haloMaterial);
    haloMesh.visible = false;
    scene.add(haloMesh);

    hoverHaloMaterial = new THREE.MeshBasicMaterial({
      color: HALO_HOVER_HEX,
      side: THREE.DoubleSide,
      transparent: true,
      opacity: 0.65,
      depthWrite: false,
    });
    hoverHaloMesh = new THREE.Mesh(haloGeometry, hoverHaloMaterial);
    hoverHaloMesh.visible = false;
    scene.add(hoverHaloMesh);

    labelCanvas = document.createElement("canvas");
    labelCanvas.setAttribute("class", "galaxy-label-canvas");
    labelCanvas.setAttribute("aria-hidden", "true");
    sizeLabelCanvas(width, height, dpr);
    labelCtx = typeof labelCanvas.getContext === "function" ? labelCanvas.getContext("2d") : null;

    container.replaceChildren(canvas, labelCanvas);
    applyCamera();

    // Input & lifecycle listeners (all tracked for clean disposal)
    addManagedListener(canvas, "contextmenu", (event) => {
      event.preventDefault();
    });

    addManagedListener(canvas, "pointerdown", (event) => {
      if (disposed) return;
      transition = null;
      dragging = true;
      dragMoved = false;
      dragMode = event.button === 2 || event.button === 1 || event.shiftKey ? "pan" : "orbit";
      dragStart = {
        x: event.clientX,
        y: event.clientY,
        theta: camState.theta,
        phi: camState.phi,
        tx: camState.target.x,
        ty: camState.target.y,
        tz: camState.target.z,
      };
      canvas.setPointerCapture?.(event.pointerId);
      renewIdleLease();
    });

    addManagedListener(canvas, "pointermove", (event) => {
      if (disposed) return;
      if (dragging) {
        const dx = event.clientX - dragStart.x;
        const dy = event.clientY - dragStart.y;
        if (Math.hypot(dx, dy) >= CLICK_DRAG_THRESHOLD_PX) dragMoved = true;

        if (dragMode === "pan") {
          camera.getWorldDirection(panForward);
          panRight.crossVectors(panForward, worldUp).normalize();
          if (panRight.lengthSq() < 1e-6) panRight.set(1, 0, 0);
          panUp.crossVectors(panRight, panForward).normalize();
          const panScale = camState.radius * 0.00145;
          camState.target.x = dragStart.tx - panRight.x * dx * panScale + panUp.x * dy * panScale;
          camState.target.y = dragStart.ty - panRight.y * dx * panScale + panUp.y * dy * panScale;
          camState.target.z = dragStart.tz - panRight.z * dx * panScale + panUp.z * dy * panScale;
        } else {
          camState.theta = dragStart.theta - dx * 0.0068;
          camState.phi = clamp(dragStart.phi - dy * 0.0062, MIN_CAMERA_PHI, MAX_CAMERA_PHI);
        }
        dirty = true;
        renewIdleLease();
        return;
      }

      const hitNode = pickNodeAtEvent(event);
      const prevHoveredId = hoveredNodeId;
      setHoveredNode(hitNode, event);
      if (hitNode || prevHoveredId) {
        renewIdleLease();
      }
    });

    const endDrag = (event) => {
      if (disposed) return;
      const wasClick = dragging && !dragMoved && event.button === 0 && dragMode === "orbit";
      dragging = false;
      if (wasClick) {
        const hitNode = pickNodeAtEvent(event);
        if (hitNode) {
          onSelectNode(hitNode.id);
        } else if (selectedNodeId) {
          onSelectNode(null);
        }
      }
      renewIdleLease();
    };
    addManagedListener(canvas, "pointerup", endDrag);
    addManagedListener(canvas, "pointercancel", () => {
      dragging = false;
      renewIdleLease();
    });
    addManagedListener(canvas, "pointerleave", () => {
      if (!dragging) setHoveredNode(null, null);
    });

    addManagedListener(canvas, "wheel", (event) => {
      if (disposed) return;
      event.preventDefault();
      transition = null;
      const factor = event.deltaY < 0 ? 1.1 : 0.91;
      camState.radius = clamp(camState.radius / factor, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS);
      dirty = true;
      renewIdleLease();
    }, { passive: false });

    addManagedListener(canvas, "keydown", (event) => {
      if (disposed) return;
      if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        camState.radius = clamp(camState.radius / 1.18, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS);
        renewIdleLease();
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        camState.radius = clamp(camState.radius / 0.85, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS);
        renewIdleLease();
      } else if (event.key === "Escape" && selectedNodeId) {
        event.preventDefault();
        onSelectNode(null);
      } else if (event.key === "0" || event.key === "r" || event.key === "R") {
        event.preventDefault();
        startTransition(defaultCam);
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        camState.theta += 0.14;
        renewIdleLease();
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        camState.theta -= 0.14;
        renewIdleLease();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        camState.phi = clamp(camState.phi - 0.1, MIN_CAMERA_PHI, MAX_CAMERA_PHI);
        renewIdleLease();
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        camState.phi = clamp(camState.phi + 0.1, MIN_CAMERA_PHI, MAX_CAMERA_PHI);
        renewIdleLease();
      }
    });

    addManagedListener(canvas, "webglcontextlost", (event) => {
      event.preventDefault();
      contextLost = true;
      stopLoop();
    });

    addManagedListener(canvas, "webglcontextrestored", () => {
      if (disposed) return;
      contextLost = false;
      if (instancedMesh?.instanceColor) instancedMesh.instanceColor.needsUpdate = true;
      if (instancedMesh) instancedMesh.instanceMatrix.needsUpdate = true;
      if (edgeGeometry) {
        edgeGeometry.getAttribute("position").needsUpdate = true;
        edgeGeometry.getAttribute("color").needsUpdate = true;
      }
      dirty = true;
      if (!isEffectivelyPaused()) {
        renderFrame();
        renewIdleLease();
      }
    });

    addManagedListener(document, "visibilitychange", () => {
      if (disposed) return;
      documentHidden = Boolean(document.hidden);
      if (documentHidden) {
        stopLoop();
      } else if (!isEffectivelyPaused()) {
        dirty = true;
        renderFrame();
        renewIdleLease();
      }
    });

    if (typeof ResizeObserver === "function") {
      resizeObserver = new ResizeObserver(() => handleResize());
      resizeObserver.observe(container);
    } else {
      addManagedListener(window, "resize", handleResize);
    }

    renderFrame();
    renewIdleLease();
  }

  init();

  function applyDisplayOptions(opts) {
    if (!opts || typeof opts !== "object") return;
    if (Number.isFinite(opts.nodeScale)) {
      displayOptions.nodeScale = clamp(opts.nodeScale, 0.35, 2.5);
    }
    if (Number.isFinite(opts.edgeOpacity)) {
      displayOptions.edgeOpacity = clamp(opts.edgeOpacity, 0, 1);
    }
    if (typeof opts.showEdges === "boolean") {
      displayOptions.showEdges = opts.showEdges;
    }
    if (typeof opts.reducedMotion === "boolean") {
      displayOptions.reducedMotion = opts.reducedMotion;
      if (displayOptions.reducedMotion && transition) {
        const dest = transition.to;
        transition = null;
        camState.theta = dest.theta;
        camState.phi = dest.phi;
        camState.radius = dest.radius;
        camState.target.x = dest.target.x;
        camState.target.y = dest.target.y;
        camState.target.z = dest.target.z;
      }
    }
  }

  return {
    render({ nodes = [], edges = [], selectedNodeId: nextSelectedId = null } = {}, opts = null) {
      if (disposed) return;
      if (opts) applyDisplayOptions(opts);
      selectedNodeId = nextSelectedId || null;
      layout = computeGalaxyLayout3D(nodes, edges);
      nodeById = new Map(layout.nodes.map((n) => [n.id, n]));
      if (hoveredNodeId && !nodeById.has(hoveredNodeId)) {
        hoveredNodeId = null;
        canvas?.classList.remove("is-hovering-node");
        onHoverNode(null, null);
      }
      defaultCam.radius = clamp(layout.boundsRadius * 1.9, DEFAULT_RADIUS, 105);
      if (guideLines) guideLines.scale.setScalar(layout.guideScale);
      rebuildConnectedSet();
      syncNodesBuffer();
      syncEdgesBuffer();
      dirty = true;
      if (!isEffectivelyPaused()) {
        renderFrame();
        renewIdleLease();
      }
    },

    resetView() {
      if (disposed) return;
      startTransition(defaultCam);
    },

    zoomBy(factor) {
      if (disposed || !Number.isFinite(factor) || factor <= 0) return;
      transition = null;
      camState.radius = clamp(camState.radius / factor, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS);
      dirty = true;
      if (!isEffectivelyPaused()) {
        renderFrame();
        renewIdleLease();
      }
    },

    focusNode(nodeId) {
      if (disposed) return;
      const target = nodeById.get(nodeId);
      if (!target) return;
      const nextRadius = Math.min(camState.radius, Math.max(12, target.r * displayOptions.nodeScale * 13));
      startTransition({
        theta: camState.theta,
        phi: camState.phi,
        radius: clamp(nextRadius, MIN_CAMERA_RADIUS, MAX_CAMERA_RADIUS),
        target: { x: target.x, y: target.y, z: target.z },
      });
    },

    pause() {
      if (disposed) return;
      externallyPaused = true;
      transition = null;
      dragging = false;
      stopLoop();
    },

    resume() {
      if (disposed) return;
      externallyPaused = false;
      if (!isEffectivelyPaused()) {
        dirty = true;
        renderFrame();
        renewIdleLease();
      }
    },

    setFrameRate(fps) {
      if (disposed) return;
      fpsCap = Number(fps) >= 45 ? 60 : 30;
      if (!isEffectivelyPaused()) renewIdleLease();
    },

    setDisplayOptions(opts) {
      if (disposed) return;
      applyDisplayOptions(opts);
      syncNodesBuffer();
      syncEdgesBuffer();
      dirty = true;
      if (!isEffectivelyPaused()) {
        renderFrame();
        renewIdleLease();
      }
    },

    getCameraState() {
      return {
        theta: camState.theta,
        phi: camState.phi,
        radius: camState.radius,
        target: { x: camState.target.x, y: camState.target.y, z: camState.target.z },
      };
    },

    setCameraState(cam) {
      if (disposed) return;
      const next = sanitizeCameraState(cam, camState);
      if (!next) return;
      transition = null;
      camState.theta = next.theta;
      camState.phi = next.phi;
      camState.radius = next.radius;
      camState.target.x = next.target.x;
      camState.target.y = next.target.y;
      camState.target.z = next.target.z;
      dirty = true;
      if (!isEffectivelyPaused()) {
        renderFrame();
        renewIdleLease();
      }
    },

    getMetrics() {
      return {
        renderer: "webgl",
        drawCalls: lastDrawCalls,
        triangles: lastTriangles,
        nodeCount: activeNodeCount,
        edgeCount: activeEdgeCount,
        fpsCap,
        paused: isEffectivelyPaused(),
        idle,
        disposed,
      };
    },

    dispose() {
      if (disposed) return;
      disposed = true;
      transition = null;
      dragging = false;
      stopLoop();

      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }

      while (listenerCleanups.length > 0) {
        const cleanup = listenerCleanups.pop();
        cleanup();
      }

      if (instancedMesh) {
        scene?.remove(instancedMesh);
        instancedMesh.dispose();
        instancedMesh = null;
      }
      if (nodeGeometry) {
        nodeGeometry.dispose();
        nodeGeometry = null;
      }
      if (nodeMaterial) {
        nodeMaterial.dispose();
        nodeMaterial = null;
      }

      if (edgeLines) {
        scene?.remove(edgeLines);
        edgeLines = null;
      }
      if (edgeGeometry) {
        edgeGeometry.dispose();
        edgeGeometry = null;
      }
      if (edgeMaterial) {
        edgeMaterial.dispose();
        edgeMaterial = null;
      }

      if (guideLines) {
        scene?.remove(guideLines);
        guideLines = null;
      }
      if (guideGeometry) {
        guideGeometry.dispose();
        guideGeometry = null;
      }
      if (guideMaterial) {
        guideMaterial.dispose();
        guideMaterial = null;
      }

      if (haloMesh) {
        scene?.remove(haloMesh);
        haloMesh = null;
      }
      if (hoverHaloMesh) {
        scene?.remove(hoverHaloMesh);
        hoverHaloMesh = null;
      }
      if (hoverHaloMaterial) {
        hoverHaloMaterial.dispose();
        hoverHaloMaterial = null;
      }
      if (haloGeometry) {
        haloGeometry.dispose();
        haloGeometry = null;
      }
      if (haloMaterial) {
        haloMaterial.dispose();
        haloMaterial = null;
      }

      if (renderer) {
        renderer.dispose();
        if (typeof renderer.forceContextLoss === "function") {
          renderer.forceContextLoss();
        }
        renderer = null;
      }

      if (labelCanvas) {
        labelCanvas.remove();
        labelCanvas = null;
      }
      labelCtx = null;

      if (canvas) {
        canvas.remove();
        canvas = null;
      }

      scene = null;
      camera = null;
      raycaster = null;
      nodeById.clear();
      connectedNodeIds.clear();
    },
  };
}
