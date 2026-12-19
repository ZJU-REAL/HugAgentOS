import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react';
import type { WikiGraphData, WikiGraphNode } from '../../types';
import { t } from '../../i18n';

interface ConceptGraphProps {
  data: WikiGraphData;
  selectedSlug?: string;
  onSelectNode?: (node: WikiGraphNode) => void;
  onExpandNode?: (node: WikiGraphNode) => void;
  onClearSelect?: () => void;
  showEdgeLabels?: boolean;
}

export interface ConceptGraphHandle { fitToView: () => void; }

interface GNode {
  x: number; y: number; vx: number; vy: number;
  slug: string; title: string; type: string; linkCount: number; pinned: boolean; raw: WikiGraphNode;
}
interface NodeEl { g: SVGGElement; circle: SVGCircleElement; text: SVGTextElement; node: GNode; }
interface EdgeEl { line: SVGLineElement; label?: SVGTextElement; labelOpacity: number; source: string; target: string; }

const SVG_NS = 'http://www.w3.org/2000/svg';
const EDGE_COLOR = 'var(--color-fill-deep)';
const EDGE_HL = 'currentColor';

function svgEl<K extends keyof SVGElementTagNameMap>(
  tag: K,
  attrs?: Record<string, string | number>,
  style?: Partial<CSSStyleDeclaration>,
): SVGElementTagNameMap[K] {
  const el = document.createElementNS(SVG_NS, tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  if (style) Object.assign(el.style, style);
  return el;
}

const nodeRadius = (n: GNode) => Math.max(5, Math.min(11, 4 + Math.log(n.linkCount + 1) * 1.8));

function setEdgeGeometry(e: EdgeEl, s: GNode, target: GNode): void {
  const dx = target.x - s.x, dy = target.y - s.y;
  const dist = Math.hypot(dx, dy) || 1;
  const ux = dx / dist, uy = dy / dist;
  const rS = nodeRadius(s) + 3, rT = nodeRadius(target) + 3;
  e.line.setAttribute('x1', String(s.x + ux * rS));
  e.line.setAttribute('y1', String(s.y + uy * rS));
  e.line.setAttribute('x2', String(target.x - ux * rT));
  e.line.setAttribute('y2', String(target.y - uy * rT));
  if (e.label) {
    e.label.setAttribute('x', String((s.x + target.x) / 2));
    e.label.setAttribute('y', String((s.y + target.y) / 2 - 4));
  }
}

export const ConceptGraph = forwardRef<ConceptGraphHandle, ConceptGraphProps>(
  function ConceptGraph({ data, selectedSlug, onSelectNode, onExpandNode, onClearSelect, showEdgeLabels }, ref) {
    const containerRef = useRef<HTMLDivElement>(null);
    const edgeLabelsVisibleRef = useRef(true);
    const nodesRef = useRef<GNode[]>([]);
    const nodeMapRef = useRef<Map<string, GNode>>(new Map());
    const nodeElsRef = useRef<NodeEl[]>([]);
    const edgeElsRef = useRef<EdgeEl[]>([]);
    const adjacencyRef = useRef<Map<string, Set<string>>>(new Map());
    const animFrameRef = useRef(0);
    const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const disposersRef = useRef<Array<() => void>>([]);
    const panZoomRef = useRef<{ getScale: () => number; flyTo: (tx: number, ty: number, s?: number, duration?: number) => void } | null>(null);
    const selectedRef = useRef<string | null>(selectedSlug || null);
    const hoveredRef = useRef<string | null>(null);
    const cbRef = useRef({ onSelectNode, onExpandNode, onClearSelect });
    cbRef.current = { onSelectNode, onExpandNode, onClearSelect };

    const paintEdgeLabel = (e: EdgeEl) => {
      if (e.label) e.label.style.opacity = String(edgeLabelsVisibleRef.current ? e.labelOpacity : 0);
    };

    const focusNode = (n: GNode) => {
      const pz = panZoomRef.current, box = containerRef.current;
      if (pz && box) pz.flyTo(box.clientWidth / 2 - n.x * pz.getScale() - 200, box.clientHeight / 2 - n.y * pz.getScale());
    };

    const applyHighlight = (slug: string, hoverSlug?: string) => {
      const adj = adjacencyRef.current;
      const neighbors = adj.get(slug);
      const hoverNeighbors = hoverSlug ? adj.get(hoverSlug) : undefined;
      for (const { g, circle, node } of nodeElsRef.current) {
        const isFocus = node.slug === slug || (!!hoverSlug && node.slug === hoverSlug);
        const isAdj = !!neighbors?.has(node.slug) || !!hoverNeighbors?.has(node.slug);
        circle.setAttribute('r', String(nodeRadius(node) + (isFocus ? 3 : 0)));
        circle.setAttribute('stroke-width', isFocus ? '3' : '2');
        circle.setAttribute('fill', node.slug === selectedRef.current ? 'var(--color-primary)' : 'currentColor');
        g.style.opacity = isFocus || isAdj ? '1' : '0.2';
      }
      for (const e of edgeElsRef.current) {
        const onFocus = e.source === slug || e.target === slug || (!!hoverSlug && (e.source === hoverSlug || e.target === hoverSlug));
        e.line.setAttribute('stroke-opacity', onFocus ? '0.5' : '0.08');
        e.line.setAttribute('stroke-width', onFocus ? '1.2' : '1');
        e.line.setAttribute('stroke', onFocus ? EDGE_HL : EDGE_COLOR);
        e.labelOpacity = onFocus ? 1 : 0.08;
        paintEdgeLabel(e);
      }
    };

    const clearHighlight = () => {
      if (selectedRef.current) { applyHighlight(selectedRef.current); return; }
      for (const { g, circle, node } of nodeElsRef.current) {
        circle.setAttribute('r', String(nodeRadius(node)));
        circle.setAttribute('stroke-width', '2');
        circle.setAttribute('fill', 'currentColor');
        g.style.opacity = '1';
      }
      for (const e of edgeElsRef.current) {
        e.line.setAttribute('stroke', EDGE_COLOR);
        e.line.setAttribute('stroke-width', '1.2');
        e.line.setAttribute('stroke-opacity', '0.4');
        e.labelOpacity = 0.85;
        paintEdgeLabel(e);
      }
    };

    const fitToView = () => {
      const container = containerRef.current, pz = panZoomRef.current, nodes = nodesRef.current;
      if (!container || !pz || !nodes.length) return;
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const n of nodes) {
        if (n.x < minX) minX = n.x;
        if (n.y < minY) minY = n.y;
        if (n.x > maxX) maxX = n.x;
        if (n.y > maxY) maxY = n.y;
      }
      const boxW = Math.max(maxX - minX, 100) + 120;
      const boxH = Math.max(maxY - minY, 100) + 120;
      const s = Math.max(0.2, Math.min(2, Math.min(container.clientWidth / boxW, container.clientHeight / boxH)));
      pz.flyTo(container.clientWidth / 2 - ((minX + maxX) / 2) * s, container.clientHeight / 2 - ((minY + maxY) / 2) * s, s);
    };

    useImperativeHandle(ref, () => ({ fitToView }));

    useEffect(() => {
      const container = containerRef.current;
      if (!container) return undefined;
      const teardown = () => {
        if (animFrameRef.current) cancelAnimationFrame(animFrameRef.current);
        if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
        for (const dispose of disposersRef.current) dispose();
        disposersRef.current = [];
      };
      teardown();
      hoveredRef.current = null;

      if (!data?.nodes.length) {
        container.innerHTML = '';
        nodesRef.current = [];
        nodeElsRef.current = [];
        edgeElsRef.current = [];
        return undefined;
      }

      const width = container.clientWidth || 800;
      const height = container.clientHeight || 600;
      const svg = svgEl('svg', { viewBox: `0 0 ${width} ${height}` }, { width: '100%', height: '100%' });
      container.innerHTML = '';
      container.appendChild(svg);
      const rootG = svg.appendChild(svgEl('g'));
      const edgeG = rootG.appendChild(svgEl('g'));
      const nodeG = rootG.appendChild(svgEl('g'));

      const adjacency = new Map<string, Set<string>>();
      for (const { source, target } of data.edges) {
        (adjacency.get(source) ?? adjacency.set(source, new Set()).get(source)!).add(target);
        (adjacency.get(target) ?? adjacency.set(target, new Set()).get(target)!).add(source);
      }
      adjacencyRef.current = adjacency;

      const nodeMap = new Map<string, GNode>();
      const ringR = Math.min(width, height) * 0.35;
      const nodes: GNode[] = data.nodes.map((n, i) => {
        const angle = (2 * Math.PI * i) / data.nodes.length;
        const node: GNode = {
          x: width / 2 + ringR * Math.cos(angle) + (Math.random() - 0.5) * 50,
          y: height / 2 + ringR * Math.sin(angle) + (Math.random() - 0.5) * 50,
          vx: 0, vy: 0, slug: n.slug, title: n.title, type: n.page_type,
          linkCount: n.link_count || 0, pinned: false, raw: n,
        };
        nodeMap.set(n.slug, node);
        return node;
      });
      nodesRef.current = nodes;
      nodeMapRef.current = nodeMap;

      const edgeEls: EdgeEl[] = [];
      for (const edge of data.edges) {
        if (!nodeMap.has(edge.source) || !nodeMap.has(edge.target)) continue;
        const line = edgeG.appendChild(svgEl(
          'line',
          { stroke: EDGE_COLOR, 'stroke-width': 1.2, 'stroke-opacity': 0.4 },
          { transition: 'stroke 0.2s, stroke-width 0.2s, stroke-opacity 0.2s' },
        ));
        let label: SVGTextElement | undefined;
        if (showEdgeLabels && edge.label) {
          label = edgeG.appendChild(svgEl(
            'text',
            { 'text-anchor': 'middle', class: 'jx-wikiGraphEdgeLabel', 'pointer-events': 'none' },
            { transition: 'opacity 0.2s' },
          ));
          label.textContent = edge.label.length > 10 ? `${edge.label.substring(0, 10)}…` : edge.label;
        }
        edgeEls.push({ line, label, labelOpacity: 0.85, source: edge.source, target: edge.target });
      }
      edgeElsRef.current = edgeEls;

      const nodeEls: NodeEl[] = nodes.map((n) => {
        const r = nodeRadius(n);
        const g = nodeG.appendChild(svgEl('g', undefined, { cursor: 'pointer', transition: 'opacity 0.2s' }));
        const circle = g.appendChild(svgEl(
          'circle',
          { r, fill: 'currentColor', stroke: 'var(--color-bg-container)', 'stroke-width': 2 },
          { transition: 'r 0.2s, stroke-width 0.2s, opacity 0.2s' },
        ));
        const text = g.appendChild(svgEl(
          'text',
          { 'text-anchor': 'middle', dy: r + 14, class: 'jx-wikiGraphNodeLabel', 'pointer-events': 'none' },
          { transition: 'opacity 0.2s' },
        ));
        text.textContent = n.title.length > 14 ? `${n.title.substring(0, 14)}…` : n.title;

        g.addEventListener('mouseenter', () => {
          if (hoverTimerRef.current) { clearTimeout(hoverTimerRef.current); hoverTimerRef.current = null; }
          const selected = selectedRef.current;
          if (selected === n.slug || hoveredRef.current === n.slug) return;
          hoveredRef.current = n.slug;
          applyHighlight(selected || n.slug, selected ? n.slug : undefined);
        });
        g.addEventListener('mouseleave', () => {
          if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
          hoverTimerRef.current = setTimeout(() => {
            hoverTimerRef.current = null;
            hoveredRef.current = null;
            if (selectedRef.current) applyHighlight(selectedRef.current); else clearHighlight();
          }, 60);
        });

        let pendingClick: ReturnType<typeof setTimeout> | null = null;
        g.addEventListener('click', (e) => {
          e.stopPropagation();
          if (pendingClick) clearTimeout(pendingClick);
          pendingClick = setTimeout(() => {
            pendingClick = null;
            selectedRef.current = n.slug;
            applyHighlight(n.slug);
            focusNode(n);
            cbRef.current.onSelectNode?.(n.raw);
          }, 220);
        });
        g.addEventListener('dblclick', (e) => {
          e.stopPropagation();
          if (pendingClick) { clearTimeout(pendingClick); pendingClick = null; }
          cbRef.current.onExpandNode?.(n.raw);
        });

        g.addEventListener('mousedown', (e: MouseEvent) => {
          if (e.button !== 0) return;
          e.stopPropagation();
          n.pinned = true;
          const getPoint = (ev: MouseEvent) => {
            const pt = svg.createSVGPoint();
            pt.x = ev.clientX; pt.y = ev.clientY;
            const ctm = rootG.getCTM()?.inverse();
            return ctm ? pt.matrixTransform(ctm) : { x: ev.clientX, y: ev.clientY };
          };
          const p0 = getPoint(e);
          const startX = p0.x - n.x, startY = p0.y - n.y;
          circle.setAttribute('stroke', 'currentColor');
          circle.setAttribute('stroke-width', '3');
          const onMove = (ev: MouseEvent) => {
            const p = getPoint(ev);
            n.x = p.x - startX; n.y = p.y - startY; n.vx = 0; n.vy = 0;
            g.setAttribute('transform', `translate(${n.x},${n.y})`);
            for (const edge of edgeEls) {
              if (edge.source !== n.slug && edge.target !== n.slug) continue;
              const sn = nodeMap.get(edge.source), tn = nodeMap.get(edge.target);
              if (sn && tn) setEdgeGeometry(edge, sn, tn);
            }
          };
          const detach = () => {
            window.removeEventListener('mousemove', onMove);
            window.removeEventListener('mouseup', onEnd);
            disposersRef.current = disposersRef.current.filter((d) => d !== detach);
          };
          const onEnd = () => {
            circle.setAttribute('stroke', 'var(--color-bg-container)');
            circle.setAttribute('stroke-width', '2');
            detach();
          };
          window.addEventListener('mousemove', onMove);
          window.addEventListener('mouseup', onEnd);
          disposersRef.current.push(detach);
        });
        return { g, circle, text, node: n };
      });
      nodeElsRef.current = nodeEls;

      let scale = 1, translateX = 0, translateY = 0, flyAnimId = 0;
      const applyTransform = () => {
        rootG.setAttribute('transform', `translate(${translateX},${translateY}) scale(${scale})`);
        for (const { text, node } of nodeEls) {
          if (node.slug === selectedRef.current || node.slug === hoveredRef.current) { text.style.opacity = '1'; continue; }
          const threshold = node.linkCount > 10 ? 0.2 : node.linkCount > 5 ? 0.35 : node.linkCount > 2 ? 0.45 : 0.5;
          text.style.opacity = scale < threshold ? '0' : '1';
        }
        edgeLabelsVisibleRef.current = scale >= 0.6;
        for (const e of edgeEls) paintEdgeLabel(e);
      };

      panZoomRef.current = {
        getScale: () => scale,
        flyTo: (tx, ty, s, duration = 400) => {
          cancelAnimationFrame(flyAnimId);
          const sx = translateX, sy = translateY, ss = scale, ts = s || scale, t0 = performance.now();
          const animate = (time: number) => {
            const p = Math.min(1, (time - t0) / duration);
            const ease = 1 - Math.pow(1 - p, 3);
            translateX = sx + (tx - sx) * ease;
            translateY = sy + (ty - sy) * ease;
            scale = ss + (ts - ss) * ease;
            applyTransform();
            if (p < 1) flyAnimId = requestAnimationFrame(animate);
          };
          flyAnimId = requestAnimationFrame(animate);
        },
      };

      const onWheel = (e: WheelEvent) => {
        e.preventDefault();
        const newScale = Math.max(0.2, Math.min(5, scale * (e.deltaY > 0 ? 0.92 : 1.08)));
        const rect = svg.getBoundingClientRect();
        const cx = e.clientX - rect.left, cy = e.clientY - rect.top;
        translateX = cx - (cx - translateX) * (newScale / scale);
        translateY = cy - (cy - translateY) * (newScale / scale);
        scale = newScale;
        applyTransform();
      };

      let panning = false, panStartX = 0, panStartY = 0, downX = 0, downY = 0;
      const isBg = (target: EventTarget | null) => (target as Element)?.tagName?.toLowerCase() === 'svg';
      const onPanStart = (e: MouseEvent) => {
        if (e.button !== 0 || !isBg(e.target)) return;
        panning = true; panStartX = e.clientX - translateX; panStartY = e.clientY - translateY;
        downX = e.clientX; downY = e.clientY;
        svg.style.cursor = 'grabbing';
      };
      const onPanMove = (e: MouseEvent) => {
        if (!panning) return;
        translateX = e.clientX - panStartX; translateY = e.clientY - panStartY;
        applyTransform();
      };
      const onPanEnd = (e: MouseEvent) => {
        if (!panning) return;
        panning = false;
        svg.style.cursor = 'default';
        if (Math.abs(e.clientX - downX) < 5 && Math.abs(e.clientY - downY) < 5 && isBg(e.target)) {
          selectedRef.current = null;
          clearHighlight();
          cbRef.current.onClearSelect?.();
        }
      };

      svg.addEventListener('wheel', onWheel, { passive: false });
      svg.addEventListener('mousedown', onPanStart);
      window.addEventListener('mousemove', onPanMove);
      window.addEventListener('mouseup', onPanEnd);
      disposersRef.current.push(() => {
        svg.removeEventListener('wheel', onWheel);
        svg.removeEventListener('mousedown', onPanStart);
        window.removeEventListener('mousemove', onPanMove);
        window.removeEventListener('mouseup', onPanEnd);
        cancelAnimationFrame(flyAnimId);
      });

      const syncGeometry = () => {
        for (const { g, node } of nodeEls) g.setAttribute('transform', `translate(${node.x},${node.y})`);
        for (const e of edgeEls) {
          const s = nodeMap.get(e.source), target = nodeMap.get(e.target);
          if (s && target) setEdgeGeometry(e, s, target);
        }
      };

      let alpha = 1.0;
      const tick = () => {
        alpha *= 0.985;
        if (alpha < 0.02) { animFrameRef.current = 0; return; }
        const sorted = [...nodes].sort((a, b) => a.x - b.x);
        const MAX_DIST = 300, MAX_DIST_SQ = 90000;
        for (let i = 0; i < sorted.length; i += 1) {
          const n1 = sorted[i];
          for (let j = i + 1; j < sorted.length; j += 1) {
            const n2 = sorted[j], dx = n2.x - n1.x;
            if (dx > MAX_DIST) break;
            const dy = n2.y - n1.y;
            if (Math.abs(dy) > MAX_DIST) continue;
            const distSq = dx * dx + dy * dy;
            if (distSq > MAX_DIST_SQ) continue;
            const dist = Math.sqrt(distSq) || 1;
            const force = ((200 * alpha) / Math.max(distSq, 100)) * 60;
            const fx = (dx / dist) * force, fy = (dy / dist) * force;
            if (!n1.pinned) { n1.vx -= fx; n1.vy -= fy; }
            if (!n2.pinned) { n2.vx += fx; n2.vy += fy; }
          }
        }
        for (const edge of edgeEls) {
          const s = nodeMap.get(edge.source), target = nodeMap.get(edge.target);
          if (!s || !target) continue;
          const dx = target.x - s.x, dy = target.y - s.y, dist = Math.hypot(dx, dy) || 1;
          const force = (dist - 120) * 0.005 * alpha;
          const fx = (dx / dist) * force, fy = (dy / dist) * force;
          if (!s.pinned) { s.vx += fx; s.vy += fy; }
          if (!target.pinned) { target.vx -= fx; target.vy -= fy; }
        }
        const gravity = Math.min(0.01, 0.001 + nodes.length * 0.00002);
        for (const n of nodes) {
          if (n.pinned) continue;
          n.vx = (n.vx + (width / 2 - n.x) * gravity * alpha) * 0.6;
          n.vy = (n.vy + (height / 2 - n.y) * gravity * alpha) * 0.6;
          const v = Math.hypot(n.vx, n.vy);
          if (v > 20) { n.vx = (n.vx / v) * 20; n.vy = (n.vy / v) * 20; }
          n.x += n.vx; n.y += n.vy;
        }
        syncGeometry();
        animFrameRef.current = requestAnimationFrame(tick);
      };

      syncGeometry();
      applyTransform();
      if (selectedRef.current && nodeMap.has(selectedRef.current)) applyHighlight(selectedRef.current);
      animFrameRef.current = requestAnimationFrame(tick);
      return teardown;
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [data]);

    useEffect(() => {
      const next = selectedSlug || null;
      if (selectedRef.current === next) return;
      selectedRef.current = next;
      if (!nodeElsRef.current.length) return;
      if (next && nodeMapRef.current.has(next)) {
        applyHighlight(next);
        focusNode(nodeMapRef.current.get(next)!);
      } else {
        clearHighlight();
      }
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [selectedSlug]);

    return <div ref={containerRef} className="jx-wikiGraphCanvas" role="img" aria-label={t('概念图谱')} />;
  },
);

export default ConceptGraph;
