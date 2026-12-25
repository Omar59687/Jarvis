/**
 * Unified Galaxy stage adapter with GPU-instanced WebGL primary renderer
 * and zero-iframe, zero-CDN, CSP-clean SVG fallback renderer.
 *
 * Security invariants:
 * - Exclusively uses document.createElementNS + setAttribute + textContent in SVG mode.
 * - ZERO dynamic markup injection, ZERO inline style attributes, ZERO external URLs.
 * - Accessible keyboard navigation (role="button", tabindex="0", Enter/Space).
 */

import { sanitizeText } from "./v1-state.mjs";

const SVG_NS = "http://www.w3.org/2000/svg";
const IDLE_LEASE_MS = 1000;
const CLICK_DRAG_THRESHOLD_PX = 5;

const CATEGORY_RING_RADIUS = Object.freeze({
  workspace: 0,
  project: 92,
  repository: 136,
  workflow: 174,
  memory: 208,
  skill: 240,
  job: 270,
  task: 298,
  report: 324,
  conversation: 348,
});

const CATEGORY_NODE_RADIUS = Object.freeze({
  workspace: 22,
  project: 16,
  repository: 13,
  workflow: 12,
  memory: 10,
  skill: 10,
  job: 11,
  task: 10,
  report: 10,
  conversation: 10,
});

const CATEGORY_PHASE = Object.freeze({
  workspace: 0,
  project: -Math.PI / 2,
  repository: -Math.PI / 4,
  workflow: 0,
  memory: Math.PI / 6,
  skill: Math.PI / 3,
  job: Math.PI * 0.52,
  task: -Math.PI * 0.72,
  report: Math.PI * 0.78,
  conversation: -Math.PI * 0.14,
});

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

/**
 * Compute deterministic radial coordinates for real Galaxy nodes & edges.
 * Pure function so layout logic is predictable and testable.
 */
export function computeGalaxyLayout(nodes, edges, width = 900, height = 640) {
  const cx = width / 2;
  const cy = height / 2;
  const scale = Math.min(width, height) / 860;
  const buckets = new Map();

  for (const node of nodes) {
    const key = node.category || node.kind || "memory";
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(node);
  }

  const positions = new Map();
  const laidOutNodes = [];

  for (const [category, items] of buckets.entries()) {
    const baseRadius = (CATEGORY_RING_RADIUS[category] ?? 220) * scale;
    const count = items.length;
    items.forEach((node, idx) => {
      let x = cx;
      let y = cy;
      if (category === "workspace" && count === 1) {
        x = cx;
        y = cy;
      } else {
        const radius = category === "workspace" ? 68 * scale : baseRadius;
        const phase = CATEGORY_PHASE[category] ?? Math.PI / 3;
        const angle = phase + (idx / Math.max(count, 1)) * Math.PI * 2;
        x = cx + Math.cos(angle) * radius;
        y = cy + Math.sin(angle) * radius;
      }
      const placed = {
        ...node,
        x,
        y,
        r: Math.max(7, (CATEGORY_NODE_RADIUS[category] ?? 10) * Math.max(scale, 0.78)),
      };
      positions.set(node.id, placed);
      laidOutNodes.push(placed);
    });
  }

  const laidOutEdges = [];
  for (const edge of edges) {
    const a = positions.get(edge.from);
    const b = positions.get(edge.to);
    if (!a || !b) continue;
    laidOutEdges.push({ ...edge, x1: a.x, y1: a.y, x2: b.x, y2: b.y });
  }

  return { cx, cy, scale, nodes: laidOutNodes, edges: laidOutEdges };
}

function svgEl(tag, attrs = {}, parent = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value !== undefined && value !== null) {
      el.setAttribute(key, String(value));
    }
  }
  if (parent) parent.append(el);
  return el;
}

function probeWebGLSupport() {
  if (typeof window === "undefined" || typeof document === "undefined") return false;
  if (typeof document.createElement !== "function") return false;
  try {
    const probe = document.createElement("canvas");
    if (!probe || typeof probe.getContext !== "function") return false;
    const ctx = probe.getContext("webgl2", { powerPreference: "low-power" })
      || probe.getContext("webgl", { powerPreference: "low-power" });
    if (!ctx) return false;
    const loseExt = typeof ctx.getExtension === "function" ? ctx.getExtension("WEBGL_lose_context") : null;
    if (loseExt && typeof loseExt.loseContext === "function") loseExt.loseContext();
    return true;
  } catch {
    return false;
  }
}

/**
 * Create the CSP-clean SVG fallback Galaxy stage with full stage interface parity.
 */
function createSvgGalaxyStage(
  container,
  {
    onSelectNode = () => {},
    onHoverNode = () => {},
    onIdleChange = () => {},
    fpsCap: initialFpsCap = 30,
    nodeScale: initialNodeScale = 1,
    edgeOpacity: initialEdgeOpacity = 1,
    showEdges: initialShowEdges = true,
    reducedMotion: initialReducedMotion = false,
  } = {},
) {
  const view = { x: 0, y: 0, zoom: 1 };
  let lastData = { nodes: [], edges: [], selectedNodeId: null };
  let dragging = false;
  let dragMoved = false;
  let dragStart = { x: 0, y: 0, vx: 0, vy: 0 };
  let disposed = false;
  let paused = false;
  let idle = false;
  let idleTimer = null;
  let fpsCap = initialFpsCap >= 45 ? 60 : 30;
  let nodeCount = 0;
  let edgeCount = 0;
  const displayOptions = {
    nodeScale: clamp(Number.isFinite(initialNodeScale) ? initialNodeScale : 1, 0.35, 2.5),
    edgeOpacity: clamp(Number.isFinite(initialEdgeOpacity) ? initialEdgeOpacity : 1, 0, 1),
    showEdges: initialShowEdges !== false,
    reducedMotion: Boolean(initialReducedMotion),
  };

  const svg = svgEl("svg", {
    class: "galaxy-svg",
    viewBox: "0 0 900 640",
    role: "img",
    "aria-label": "Interactive Jarvis Knowledge Galaxy",
  });
  const world = svgEl("g", { class: "galaxy-world" }, svg);
  const ringsGroup = svgEl("g", { class: "galaxy-rings", "aria-hidden": "true" }, world);
  const edgesGroup = svgEl("g", { class: "galaxy-edges", "aria-hidden": "true" }, world);
  const nodesGroup = svgEl("g", { class: "galaxy-nodes" }, world);

  container.replaceChildren(svg);

  function clearIdleTimer() {
    if (idleTimer !== null) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  }

  function renewIdleLease() {
    if (disposed || paused) return;
    clearIdleTimer();
    if (idle) {
      idle = false;
      onIdleChange(false);
    }
    idleTimer = setTimeout(() => {
      idleTimer = null;
      if (disposed || paused) return;
      idle = true;
      onIdleChange(true);
    }, IDLE_LEASE_MS);
  }

  function applyTransform() {
    world.setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.zoom})`);
  }

  function renderRings(cx, cy, scale) {
    ringsGroup.replaceChildren();
    for (const r of [92, 136, 174, 208, 240, 270, 298, 324, 348]) {
      svgEl("circle", {
        cx,
        cy,
        r: Math.round(r * scale),
        class: "orbit-contour",
      }, ringsGroup);
    }
  }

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
    }
  }

  function render({ nodes = [], edges = [], selectedNodeId = null } = {}, opts = null) {
    if (disposed) return;
    if (opts) applyDisplayOptions(opts);
    lastData = { nodes, edges, selectedNodeId };
    const layout = computeGalaxyLayout(nodes, edges, 900, 640);
    nodeCount = layout.nodes.length;
    edgeCount = layout.edges.length;
    renderRings(layout.cx, layout.cy, layout.scale);

    edgesGroup.replaceChildren();
    edgesGroup.setAttribute("opacity", String(displayOptions.edgeOpacity));
    if (displayOptions.showEdges) {
      for (const edge of layout.edges) {
        const isHighlighted = selectedNodeId
          && (edge.from === selectedNodeId || edge.to === selectedNodeId);
        svgEl("line", {
          x1: edge.x1.toFixed(1),
          y1: edge.y1.toFixed(1),
          x2: edge.x2.toFixed(1),
          y2: edge.y2.toFixed(1),
          class: isHighlighted ? "galaxy-edge is-active" : "galaxy-edge",
        }, edgesGroup);
      }
    }

    nodesGroup.replaceChildren();
    for (const node of layout.nodes) {
      const scaledR = Math.max(5, node.r * displayOptions.nodeScale);
      const isSelected = node.id === selectedNodeId;
      const g = svgEl("g", {
        class: `galaxy-node cat-${node.category}${isSelected ? " is-selected" : ""}${node.hasPendingApproval ? " is-pending" : ""}`,
        transform: `translate(${node.x.toFixed(1)} ${node.y.toFixed(1)})`,
        role: "button",
        tabindex: "0",
        "aria-label": `${sanitizeText(node.label, 80)} (${node.category})`,
        "aria-pressed": isSelected ? "true" : "false",
        "data-node-id": node.id,
      }, nodesGroup);

      svgEl("circle", {
        class: "node-halo",
        r: (scaledR + 7).toFixed(1),
      }, g);
      svgEl("circle", {
        class: "node-core",
        r: scaledR.toFixed(1),
      }, g);

      const labelText = node.label.length > 26 ? `${node.label.slice(0, 25)}…` : node.label;
      const text = svgEl("text", {
        class: "node-label",
        y: (scaledR + 16).toFixed(1),
        "text-anchor": "middle",
      }, g);
      text.textContent = labelText;

      g.addEventListener("click", (event) => {
        event.stopPropagation();
        renewIdleLease();
        onSelectNode(node.id);
      });
      g.addEventListener("pointerenter", (event) => {
        renewIdleLease();
        onHoverNode(
          {
            ...node,
            label: sanitizeText(node.label, 80),
            subtitle: sanitizeText(node.subtitle || "", 120),
          },
          { clientX: event.clientX, clientY: event.clientY },
        );
      });
      g.addEventListener("pointerleave", () => {
        onHoverNode(null, null);
      });
      g.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          renewIdleLease();
          onSelectNode(node.id);
        }
      });
    }

    applyTransform();
    renewIdleLease();
  }

  const onPointerDown = (event) => {
    if (disposed || event.target.closest?.(".galaxy-node")) return;
    dragging = true;
    dragMoved = false;
    dragStart = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
    svg.setPointerCapture?.(event.pointerId);
    renewIdleLease();
  };
  const onPointerMove = (event) => {
    if (disposed || !dragging) return;
    const dx = event.clientX - dragStart.x;
    const dy = event.clientY - dragStart.y;
    if (Math.hypot(dx, dy) >= CLICK_DRAG_THRESHOLD_PX) dragMoved = true;
    view.x = dragStart.vx + dx;
    view.y = dragStart.vy + dy;
    applyTransform();
    renewIdleLease();
  };
  const endDrag = (event) => {
    const wasClick = dragging
      && !dragMoved
      && event?.type === "pointerup"
      && event.button === 0
      && !event.target?.closest?.(".galaxy-node");
    dragging = false;
    if (wasClick) {
      onSelectNode(null);
    }
    renewIdleLease();
  };
  const onWheel = (event) => {
    if (disposed) return;
    event.preventDefault();
    const factor = event.deltaY < 0 ? 1.1 : 0.9;
    view.zoom = clamp(view.zoom * factor, 0.55, 2.4);
    applyTransform();
    renewIdleLease();
  };

  svg.addEventListener("pointerdown", onPointerDown);
  svg.addEventListener("pointermove", onPointerMove);
  svg.addEventListener("pointerup", endDrag);
  svg.addEventListener("pointercancel", endDrag);
  svg.addEventListener("wheel", onWheel, { passive: false });

  renewIdleLease();

  return {
    render,
    resetView() {
      if (disposed) return;
      view.x = 0;
      view.y = 0;
      view.zoom = 1;
      applyTransform();
      renewIdleLease();
    },
    zoomBy(factor) {
      if (disposed || !Number.isFinite(factor) || factor <= 0) return;
      view.zoom = clamp(view.zoom * factor, 0.55, 2.4);
      applyTransform();
      renewIdleLease();
    },
    focusNode(nodeId) {
      if (disposed) return;
      const layout = computeGalaxyLayout(lastData.nodes, lastData.edges, 900, 640);
      const target = layout.nodes.find((n) => n.id === nodeId);
      if (!target) return;
      view.zoom = Math.max(view.zoom, 1.25);
      view.x = 450 - target.x * view.zoom;
      view.y = 320 - target.y * view.zoom;
      applyTransform();
      renewIdleLease();
    },
    pause() {
      if (disposed) return;
      paused = true;
      dragging = false;
      clearIdleTimer();
    },
    resume() {
      if (disposed) return;
      paused = false;
      renewIdleLease();
    },
    setFrameRate(fps) {
      if (disposed) return;
      fpsCap = Number(fps) >= 45 ? 60 : 30;
    },
    setDisplayOptions(opts) {
      if (disposed) return;
      applyDisplayOptions(opts);
      render(lastData);
    },
    getCameraState() {
      return { x: view.x, y: view.y, zoom: view.zoom };
    },
    setCameraState(cam) {
      if (disposed || !cam || typeof cam !== "object") return;
      if (Number.isFinite(cam.x)) view.x = cam.x;
      if (Number.isFinite(cam.y)) view.y = cam.y;
      if (Number.isFinite(cam.zoom)) view.zoom = clamp(cam.zoom, 0.55, 2.4);
      applyTransform();
      renewIdleLease();
    },
    getMetrics() {
      return {
        renderer: "svg",
        drawCalls: 0,
        triangles: 0,
        nodeCount,
        edgeCount,
        fpsCap,
        paused,
        idle,
        disposed,
      };
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      clearIdleTimer();
      svg.removeEventListener("pointerdown", onPointerDown);
      svg.removeEventListener("pointermove", onPointerMove);
      svg.removeEventListener("pointerup", endDrag);
      svg.removeEventListener("pointercancel", endDrag);
      svg.removeEventListener("wheel", onWheel);
      svg.remove?.();
    },
  };
}

/**
 * Mount the unified interactive Galaxy stage inside a container element.
 * Attempts the GPU-instanced WebGL renderer from ./galaxy-webgl.mjs first,
 * falling back seamlessly to the CSP-clean SVG stage if WebGL is unavailable.
 */
export function createGalaxyStage(container, callbacks = {}) {
  const options = { ...callbacks };
  let activeStage = createSvgGalaxyStage(container, options);
  let disposed = false;
  let lastGraph = null;
  let lastRenderOpts = null;
  let pendingFps = Number(options.fpsCap) >= 45 ? 60 : 30;
  let pendingDisplayOpts = null;
  let pendingPaused = false;
  let explicitWebGLCamera = null;
  let pendingFocusId = null;

  if (!options.preferSvg && probeWebGLSupport()) {
    import("./galaxy-webgl.mjs")
      .then((mod) => {
        if (disposed || typeof mod?.createWebGLGalaxyStage !== "function") return;
        let webglStage = null;
        try {
          webglStage = mod.createWebGLGalaxyStage(container, {
            ...options,
            fpsCap: pendingFps,
            ...(pendingDisplayOpts || {}),
          });
        } catch {
          // WebGL context creation or Three.js initialization failed — keep SVG fallback.
          return;
        }
        const prevStage = activeStage;
        activeStage = webglStage;
        prevStage.dispose();

        if (pendingPaused) activeStage.pause();
        if (pendingDisplayOpts) activeStage.setDisplayOptions(pendingDisplayOpts);
        activeStage.setFrameRate(pendingFps);
        if (lastGraph) activeStage.render(lastGraph, lastRenderOpts);
        if (explicitWebGLCamera) activeStage.setCameraState(explicitWebGLCamera);
        if (pendingFocusId) {
          const focusId = pendingFocusId;
          pendingFocusId = null;
          activeStage.focusNode(focusId);
        }
      })
      .catch(() => {
        // Module unavailable or WebGL failed to load — keep SVG fallback active.
      });
  }

  return {
    render(graph, opts) {
      if (disposed) return;
      lastGraph = graph;
      lastRenderOpts = opts;
      activeStage.render(graph, opts);
    },
    resetView() {
      if (disposed) return;
      pendingFocusId = null;
      explicitWebGLCamera = null;
      activeStage.resetView();
    },
    zoomBy(factor) {
      if (disposed) return;
      activeStage.zoomBy(factor);
    },
    focusNode(nodeId) {
      if (disposed) return;
      pendingFocusId = nodeId;
      activeStage.focusNode(nodeId);
    },
    pause() {
      if (disposed) return;
      pendingPaused = true;
      activeStage.pause();
    },
    resume() {
      if (disposed) return;
      pendingPaused = false;
      activeStage.resume();
    },
    setFrameRate(fps) {
      if (disposed) return;
      pendingFps = Number(fps) >= 45 ? 60 : 30;
      activeStage.setFrameRate(pendingFps);
    },
    setDisplayOptions(opts) {
      if (disposed) return;
      pendingDisplayOpts = { ...(pendingDisplayOpts || {}), ...(opts || {}) };
      activeStage.setDisplayOptions(opts);
    },
    getCameraState() {
      return activeStage.getCameraState();
    },
    setCameraState(cam) {
      if (disposed) return;
      if (cam && typeof cam === "object" && Number.isFinite(cam.radius) && Number.isFinite(cam.theta)) {
        explicitWebGLCamera = cam;
      }
      activeStage.setCameraState(cam);
    },
    getMetrics() {
      return activeStage.getMetrics();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      activeStage.dispose();
    },
  };
}
