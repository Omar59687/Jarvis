/**
 * Zero-iframe, zero-CDN, CSP-clean SVG Galaxy stage renderer.
 *
 * Security invariants:
 * - Exclusively uses document.createElementNS + setAttribute + textContent.
 * - ZERO innerHTML, ZERO inline style attributes, ZERO external URLs.
 * - Accessible keyboard navigation (role="button", tabindex="0", Enter/Space).
 */

import { sanitizeText } from "./v1-state.mjs";

const SVG_NS = "http://www.w3.org/2000/svg";

const CATEGORY_RING_RADIUS = Object.freeze({
  workspace: 0,
  project: 118,
  repository: 196,
  workflow: 262,
  memory: 318,
  skill: 368,
});

const CATEGORY_NODE_RADIUS = Object.freeze({
  workspace: 22,
  project: 16,
  repository: 13,
  workflow: 12,
  memory: 10,
  skill: 10,
});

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
    const key = node.category || "memory";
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
        const phase = category === "project" ? -Math.PI / 2
          : category === "repository" ? -Math.PI / 4
          : category === "workflow" ? 0
          : category === "memory" ? Math.PI / 6
          : Math.PI / 3;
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

/**
 * Mount the interactive SVG Galaxy directly inside a container element.
 */
export function createGalaxyStage(container, { onSelectNode = () => {} } = {}) {
  const view = { x: 0, y: 0, zoom: 1 };
  let lastData = { nodes: [], edges: [], selectedNodeId: null };
  let dragging = false;
  let dragStart = { x: 0, y: 0, vx: 0, vy: 0 };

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

  function applyTransform() {
    world.setAttribute("transform", `translate(${view.x} ${view.y}) scale(${view.zoom})`);
  }

  function renderRings(cx, cy, scale) {
    ringsGroup.replaceChildren();
    for (const r of [118, 196, 262, 318, 368]) {
      svgEl("circle", {
        cx,
        cy,
        r: Math.round(r * scale),
        class: "orbit-contour",
      }, ringsGroup);
    }
  }

  function render({ nodes = [], edges = [], selectedNodeId = null } = {}) {
    lastData = { nodes, edges, selectedNodeId };
    const layout = computeGalaxyLayout(nodes, edges, 900, 640);
    renderRings(layout.cx, layout.cy, layout.scale);

    edgesGroup.replaceChildren();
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

    nodesGroup.replaceChildren();
    for (const node of layout.nodes) {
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
        r: (node.r + 7).toFixed(1),
      }, g);
      svgEl("circle", {
        class: "node-core",
        r: node.r.toFixed(1),
      }, g);

      const labelText = node.label.length > 26 ? `${node.label.slice(0, 25)}…` : node.label;
      const text = svgEl("text", {
        class: "node-label",
        y: (node.r + 16).toFixed(1),
        "text-anchor": "middle",
      }, g);
      text.textContent = labelText;

      g.addEventListener("click", (event) => {
        event.stopPropagation();
        onSelectNode(node.id);
      });
      g.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelectNode(node.id);
        }
      });
    }

    applyTransform();
  }

  svg.addEventListener("pointerdown", (event) => {
    if (event.target.closest(".galaxy-node")) return;
    dragging = true;
    dragStart = { x: event.clientX, y: event.clientY, vx: view.x, vy: view.y };
    svg.setPointerCapture?.(event.pointerId);
  });
  svg.addEventListener("pointermove", (event) => {
    if (!dragging) return;
    view.x = dragStart.vx + (event.clientX - dragStart.x);
    view.y = dragStart.vy + (event.clientY - dragStart.y);
    applyTransform();
  });
  const endDrag = () => { dragging = false; };
  svg.addEventListener("pointerup", endDrag);
  svg.addEventListener("pointercancel", endDrag);
  svg.addEventListener("wheel", (event) => {
    event.preventDefault();
    const factor = event.deltaY < 0 ? 1.1 : 0.9;
    view.zoom = Math.max(0.55, Math.min(2.4, view.zoom * factor));
    applyTransform();
  }, { passive: false });

  return {
    render,
    resetView() {
      view.x = 0;
      view.y = 0;
      view.zoom = 1;
      applyTransform();
    },
    zoomBy(factor) {
      view.zoom = Math.max(0.55, Math.min(2.4, view.zoom * factor));
      applyTransform();
    },
    focusNode(nodeId) {
      const layout = computeGalaxyLayout(lastData.nodes, lastData.edges, 900, 640);
      const target = layout.nodes.find((n) => n.id === nodeId);
      if (!target) return;
      view.zoom = Math.max(view.zoom, 1.25);
      view.x = 450 - target.x * view.zoom;
      view.y = 320 - target.y * view.zoom;
      applyTransform();
    },
  };
}
