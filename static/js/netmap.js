/* SENTINEL Interactive Radial Cluster Network Topology Map */
window.SentinelNetMap = (function () {
  const { escapeHtml, navigate } = window.Sentinel;

  let nodes = [];
  let edges = [];
  let rawData = null;

  let cam = { x: 0, y: 0, zoom: 1 };
  let hoveredId = null;
  let selectedId = null;
  let dragNode = null;
  let isPanning = false;
  let panStart = { x: 0, y: 0, cx: 0, cy: 0 };
  let searchQ = "";
  let showStopped = true;
  let showLan = true;
  let showPorts = true;
  let animFrame = null;
  let pulsePhase = 0;

  function guessIcon(node) {
    const n = `${node.name} ${node.image || ""}`.toLowerCase();
    if (node.kind === "host") return "router";
    if (node.kind === "gateway") return "globe";
    if (node.kind === "vpn") return "shield";
    if (node.kind === "network") return "switch";
    if (node.kind === "lan") return "device";
    if (/postgres|mariadb|mysql|mongo|redis|db/.test(n)) return "db";
    if (/vault|adguard|gluetun|auth|guard/.test(n)) return "shield";
    if (/jellyfin|plex|radarr|sonarr|prowlarr|seerr|qbittorrent/.test(n)) return "media";
    if (/nginx|apache|httpd|cloudflared|site|caddy|traefik/.test(n)) return "web";
    if (/minecraft|game/.test(n)) return "cube";
    return "container";
  }

  function buildGraph(data) {
    rawData = data;
    nodes = [];
    edges = [];
    if (!data) return;

    const host = data.host || {};
    const hostLan = (host.ips || []).find((i) => i.kind === "physical");
    const hostVpn = (host.ips || []).find((i) => i.kind === "vpn");
    const hostIp = hostLan ? hostLan.ip : (host.ips?.[0]?.ip || "127.0.0.1");

    // Center node: Host Server
    nodes.push({
      id: "host",
      kind: "host",
      name: host.hostname || "Server Host",
      sub: hostIp,
      sub2: hostVpn ? hostVpn.ip : "",
      x: 0,
      y: 0,
      r: 28,
      state: "running",
      meta: {
        Role: "Primary Linux Host",
        "LAN IP": hostIp,
        "VPN IP": hostVpn ? `${hostVpn.ip} (${hostVpn.iface})` : "None",
        Gateway: host.gateway || "-",
        DNS: (host.dns || []).join(", ") || "-",
      },
    });

    // Gateway node (left-top or left)
    const gwIp = (host.gateway || "").split(" ")[0];
    if (gwIp && gwIp !== "-") {
      nodes.push({
        id: "gateway",
        kind: "gateway",
        name: "Default Gateway",
        sub: gwIp,
        x: -320,
        y: -15,
        r: 22,
        state: "running",
        meta: { Role: "Router / Upstream Gateway", IP: gwIp, Route: host.gateway },
      });
      edges.push({ from: "host", to: "gateway", kind: "backbone", dashed: false });
    }

    // VPN node (top-right)
    if (hostVpn) {
      nodes.push({
        id: "vpn",
        kind: "vpn",
        name: hostVpn.iface,
        sub: hostVpn.ip,
        x: 310,
        y: -175,
        r: 21,
        state: "running",
        meta: { Role: "VPN / Mesh Interface", Interface: hostVpn.iface, IP: hostVpn.ip },
      });
      edges.push({ from: "host", to: "vpn", kind: "vpn", dashed: true });
    }

    // LAN neighbors (around left-bottom / right-top outer arc)
    if (showLan) {
      const neigh = (data.neighbors || []).filter((n) => n.ip !== gwIp).slice(0, 10);
      neigh.forEach((n, idx) => {
        const angle = Math.PI * 0.78 + (idx / Math.max(1, neigh.length)) * Math.PI * 0.44;
        const dist = 355 + (idx % 2) * 55;
        const nid = `lan:${n.ip}`;
        nodes.push({
          id: nid,
          kind: "lan",
          name: `LAN Device`,
          sub: n.ip,
          x: Math.cos(angle) * dist,
          y: Math.sin(angle) * dist,
          r: 18,
          state: "lan",
          meta: { Role: "LAN Neighbor (ARP)", IP: n.ip, MAC: n.mac || "-", Interface: n.dev, State: n.state },
        });
        edges.push({ from: gwIp && gwIp !== "-" ? "gateway" : "host", to: nid, kind: "lan", dashed: true });
      });
    }

    // Docker Networks (Inner Ring) + Containers (Outer Radial Clusters)
    const dnets = (data.docker_networks || []).filter((dn) => {
      const cts = (dn.containers || []).filter((c) => showStopped || c.state === "running");
      return cts.length > 0 || dn.name === "bridge";
    });

    const containerNodes = new Map();
    const netCount = Math.max(1, dnets.length);

    // Distribute Docker networks around a full circle (avoiding gateway angle ~PI)
    dnets.forEach((dn, ni) => {
      const startAngle = -Math.PI * 0.72;
      const sweep = Math.PI * 1.62;
      const angle = netCount === 1 ? 0 : startAngle + (ni / Math.max(1, netCount - 1)) * sweep;
      const netDist = netCount <= 4 ? 155 : 175;
      const nx = Math.cos(angle) * netDist;
      const ny = Math.sin(angle) * netDist;
      const netId = `net:${dn.name}`;

      const cts = (dn.containers || []).filter((c) => showStopped || c.state === "running");
      nodes.push({
        id: netId,
        kind: "network",
        name: dn.name,
        sub: dn.subnet || dn.driver,
        x: nx,
        y: ny,
        r: 20,
        state: "network",
        meta: {
          Role: "Docker Network",
          Driver: dn.driver || "bridge",
          Subnet: dn.subnet || "-",
          Gateway: dn.gateway || "-",
          Containers: String(cts.length),
        },
      });
      edges.push({ from: "host", to: netId, kind: "network", dashed: false });

      // Place containers belonging to this network in a clean fan around it
      cts.forEach((c, ci) => {
        const cid = `ct:${c.id}`;
        if (!containerNodes.has(cid)) {
          const fanSpread = Math.min(Math.PI * 0.55, Math.max(0.28, cts.length * 0.22));
          const offset = cts.length === 1 ? 0 : -fanSpread / 2 + (ci / (cts.length - 1)) * fanSpread;
          const cAngle = angle + offset;
          const ringLayer = Math.floor(ci / 5);
          const cDist = netDist + 135 + ringLayer * 72 + (ci % 2) * 28;
          const pubPorts = (c.ports || []).filter((p) => p.includes("->"));

          const nodeObj = {
            id: cid,
            kind: "container",
            name: c.name,
            sub: c.ip || c.state,
            sub2: pubPorts[0] ? `:${pubPorts[0].split("->")[0].split(":").pop()}` : "",
            image: c.image || "",
            x: Math.cos(cAngle) * cDist,
            y: Math.sin(cAngle) * cDist,
            r: 20,
            state: c.state,
            ports: pubPorts,
            networks: [dn.name],
            meta: {
              Role: "Docker Container",
              Status: c.state,
              Image: c.image || "-",
              "Container IP": c.ip || "-",
              MAC: c.mac || "-",
              Networks: dn.name,
              "Published Ports": pubPorts.join(", ") || "Internal only",
            },
          };
          containerNodes.set(cid, nodeObj);
          nodes.push(nodeObj);

          if (showPorts && pubPorts.length > 0 && c.state === "running") {
            edges.push({ from: "host", to: cid, kind: "port", dashed: true });
          }
        } else {
          const existing = containerNodes.get(cid);
          if (!existing.networks.includes(dn.name)) {
            existing.networks.push(dn.name);
            existing.meta.Networks = existing.networks.join(", ");
          }
        }
        edges.push({ from: netId, to: cid, kind: c.state === "running" ? "container" : "stopped", dashed: c.state !== "running" });
      });
    });

    // Gentle overlap relaxation so no two node circles ever collide
    for (let iter = 0; iter < 55; iter++) {
      for (let i = 0; i < nodes.length; i++) {
        for (let j = i + 1; j < nodes.length; j++) {
          const a = nodes[i], b = nodes[j];
          const dx = b.x - a.x;
          const dy = b.y - a.y;
          const dist = Math.hypot(dx, dy) || 0.01;
          const minDist = a.r + b.r + 54;
          if (dist < minDist) {
            const push = (minDist - dist) * 0.36;
            const ux = dx / dist, uy = dy / dist;
            if (a.id !== "host") { a.x -= ux * push; a.y -= uy * push; }
            if (b.id !== "host") { b.x += ux * push; b.y += uy * push; }
          }
        }
      }
    }

    nodes.forEach((n) => { n.icon = guessIcon(n); });
    const cntEl = document.getElementById("netmap-node-count");
    if (cntEl) cntEl.textContent = `${nodes.length} nodes · ${edges.length} links`;
    fitView();
  }

  function fitView() {
    const canvas = document.getElementById("netmap-canvas");
    if (!canvas || !nodes.length) return;
    const w = canvas.clientWidth || 800;
    const h = canvas.clientHeight || 540;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    nodes.forEach((n) => {
      minX = Math.min(minX, n.x - 65);
      maxX = Math.max(maxX, n.x + 65);
      minY = Math.min(minY, n.y - 45);
      maxY = Math.max(maxY, n.y + 65);
    });
    const bw = Math.max(200, maxX - minX);
    const bh = Math.max(200, maxY - minY);
    cam.zoom = Math.max(0.35, Math.min(1.15, Math.min((w - 50) / bw, (h - 60) / bh)));
    cam.x = -((minX + maxX) / 2);
    cam.y = -((minY + maxY) / 2);
  }

  function screenToWorld(sx, sy, canvas) {
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    return {
      x: (sx - w / 2) / cam.zoom - cam.x,
      y: (sy - h / 2) / cam.zoom - cam.y,
    };
  }

  function findNodeAt(wx, wy) {
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      if (Math.hypot(wx - n.x, wy - n.y) <= n.r + 6) return n;
    }
    return null;
  }

  function drawNodeIcon(ctx, icon, x, y, r) {
    ctx.save();
    ctx.translate(x, y);
    ctx.strokeStyle = "#061024";
    ctx.fillStyle = "#061024";
    ctx.lineWidth = 1.9;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    const s = r * 0.48;

    if (icon === "router") {
      ctx.strokeRect(-s, 0, s * 2, s * 0.72);
      ctx.beginPath();
      ctx.moveTo(-s * 0.55, 0); ctx.lineTo(-s * 0.8, -s * 0.85);
      ctx.moveTo(s * 0.55, 0); ctx.lineTo(s * 0.8, -s * 0.85);
      ctx.moveTo(0, 0); ctx.lineTo(0, -s * 0.65);
      ctx.stroke();
    } else if (icon === "switch") {
      ctx.strokeRect(-s, -s * 0.45, s * 2, s * 0.9);
      ctx.beginPath();
      ctx.moveTo(-s * 0.55, 0); ctx.lineTo(s * 0.55, 0);
      ctx.moveTo(-s * 0.2, -s * 0.25); ctx.lineTo(-s * 0.55, 0); ctx.lineTo(-s * 0.2, s * 0.25);
      ctx.moveTo(s * 0.2, -s * 0.25); ctx.lineTo(s * 0.55, 0); ctx.lineTo(s * 0.2, s * 0.25);
      ctx.stroke();
    } else if (icon === "db") {
      ctx.beginPath();
      ctx.ellipse(0, -s * 0.5, s * 0.72, s * 0.28, 0, 0, Math.PI * 2);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(-s * 0.72, -s * 0.5); ctx.lineTo(-s * 0.72, s * 0.5);
      ctx.moveTo(s * 0.72, -s * 0.5); ctx.lineTo(s * 0.72, s * 0.5);
      ctx.ellipse(0, s * 0.5, s * 0.72, s * 0.28, 0, 0, Math.PI);
      ctx.stroke();
    } else if (icon === "shield") {
      ctx.beginPath();
      ctx.moveTo(0, -s * 0.85);
      ctx.lineTo(s * 0.75, -s * 0.45);
      ctx.lineTo(s * 0.65, s * 0.3);
      ctx.lineTo(0, s * 0.85);
      ctx.lineTo(-s * 0.65, s * 0.3);
      ctx.lineTo(-s * 0.75, -s * 0.45);
      ctx.closePath();
      ctx.stroke();
    } else if (icon === "globe" || icon === "web") {
      ctx.beginPath();
      ctx.arc(0, 0, s * 0.78, 0, Math.PI * 2);
      ctx.moveTo(-s * 0.78, 0); ctx.lineTo(s * 0.78, 0);
      ctx.ellipse(0, 0, s * 0.38, s * 0.78, 0, 0, Math.PI * 2);
      ctx.stroke();
    } else if (icon === "media") {
      ctx.beginPath();
      ctx.moveTo(-s * 0.45, -s * 0.65);
      ctx.lineTo(s * 0.72, 0);
      ctx.lineTo(-s * 0.45, s * 0.65);
      ctx.closePath();
      ctx.fill();
    } else if (icon === "device") {
      ctx.strokeRect(-s * 0.8, -s * 0.55, s * 1.6, s * 0.95);
      ctx.beginPath();
      ctx.moveTo(-s * 0.4, s * 0.75); ctx.lineTo(s * 0.4, s * 0.75);
      ctx.moveTo(0, s * 0.4); ctx.lineTo(0, s * 0.75);
      ctx.stroke();
    } else {
      // Container box icon
      ctx.strokeRect(-s * 0.78, -s * 0.65, s * 1.56, s * 1.3);
      ctx.beginPath();
      ctx.moveTo(-s * 0.28, -s * 0.65); ctx.lineTo(-s * 0.28, s * 0.65);
      ctx.moveTo(s * 0.28, -s * 0.65); ctx.lineTo(s * 0.28, s * 0.65);
      ctx.stroke();
    }
    ctx.restore();
  }

  function nodeColors(n) {
    if (n.kind === "host") return { fill: "#ff2e97", fill2: "#00d4ff", glow: "rgba(255,46,151,0.55)", ring: "#ffffff" };
    if (n.kind === "network") return { fill: "#9333ea", fill2: "#ff2e97", glow: "rgba(168,85,247,0.5)", ring: "#e9d5ff" };
    if (n.kind === "gateway" || n.kind === "vpn") return { fill: "#0ea5e9", fill2: "#38bdf8", glow: "rgba(0,212,255,0.5)", ring: "#bae6fd" };
    if (n.kind === "lan") return { fill: "#64748b", fill2: "#94a3b8", glow: "rgba(148,163,184,0.35)", ring: "#cbd5e1" };
    if (n.state === "running") return { fill: "#2563eb", fill2: "#00d4ff", glow: "rgba(0,212,255,0.48)", ring: "#7dd3fc" };
    return { fill: "#9d174d", fill2: "#ff2e97", glow: "rgba(255,46,151,0.38)", ring: "#fbcfe8" };
  }

  function render() {
    const canvas = document.getElementById("netmap-canvas");
    if (!canvas) return;
    if (window.Sentinel.getRoute() !== "network") {
      animFrame = null;
      return;
    }

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth || 800;
    const h = canvas.clientHeight || 540;
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const byId = new Map(nodes.map((n) => [n.id, n]));
    const focusId = hoveredId || selectedId;
    const connectedSet = new Set();
    if (focusId) {
      connectedSet.add(focusId);
      edges.forEach((e) => {
        if (e.from === focusId) connectedSet.add(e.to);
        if (e.to === focusId) connectedSet.add(e.from);
      });
    }

    const q = searchQ.trim().toLowerCase();
    const matchesSearch = (n) =>
      !q ||
      n.name.toLowerCase().includes(q) ||
      (n.sub || "").toLowerCase().includes(q) ||
      (n.image || "").toLowerCase().includes(q) ||
      (n.ports || []).some((p) => p.toLowerCase().includes(q));

    ctx.save();
    ctx.translate(w / 2, h / 2);
    ctx.scale(cam.zoom, cam.zoom);
    ctx.translate(cam.x, cam.y);

    // Draw edges
    pulsePhase = (pulsePhase + 0.0045) % 1;
    edges.forEach((e, idx) => {
      const a = byId.get(e.from);
      const b = byId.get(e.to);
      if (!a || !b) return;
      const isFocusEdge = !focusId || (e.from === focusId || e.to === focusId);
      const isSearchEdge = !q || matchesSearch(a) || matchesSearch(b);
      const alpha = isFocusEdge && isSearchEdge ? 0.72 : 0.12;

      ctx.save();
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      if (e.dashed) ctx.setLineDash([6, 5]);
      if (e.kind === "port") {
        ctx.strokeStyle = `rgba(255, 46, 151, ${alpha * 0.9})`;
        ctx.lineWidth = isFocusEdge && focusId ? 1.8 : 1.1;
      } else if (e.kind === "backbone" || e.kind === "network") {
        ctx.strokeStyle = `rgba(0, 212, 255, ${alpha})`;
        ctx.lineWidth = isFocusEdge && focusId ? 2.4 : 1.6;
      } else if (e.kind === "stopped") {
        ctx.strokeStyle = `rgba(255, 98, 180, ${alpha * 0.55})`;
        ctx.lineWidth = 1.1;
      } else {
        ctx.strokeStyle = `rgba(56, 152, 255, ${alpha * 0.85})`;
        ctx.lineWidth = isFocusEdge && focusId ? 2.0 : 1.25;
      }
      ctx.stroke();
      ctx.restore();

      // Subtle animated packet dot along live backbone/container/port links
      if (alpha > 0.4 && (e.kind === "backbone" || e.kind === "network" || e.kind === "port")) {
        const t = (pulsePhase + (idx * 0.17)) % 1;
        const px = a.x + (b.x - a.x) * t;
        const py = a.y + (b.y - a.y) * t;
        ctx.beginPath();
        ctx.arc(px, py, 2.3, 0, Math.PI * 2);
        ctx.fillStyle = e.kind === "port" ? "#ff62b4" : "#5ce8ff";
        ctx.fill();
      }
    });

    // Draw circular nodes & labels (OPSWAT Cluster View aesthetic)
    nodes.forEach((n) => {
      const cols = nodeColors(n);
      const isFocused = !focusId || connectedSet.has(n.id);
      const isMatch = matchesSearch(n);
      const dim = !(isFocused && isMatch);
      const isHighlight = n.id === hoveredId || n.id === selectedId || (q && isMatch);

      ctx.save();
      ctx.globalAlpha = dim ? 0.2 : 1;

      // Outer glow halo
      const grad = ctx.createLinearGradient(n.x - n.r, n.y - n.r, n.x + n.r, n.y + n.r);
      grad.addColorStop(0, cols.fill);
      grad.addColorStop(1, cols.fill2);

      ctx.save();
      ctx.shadowColor = cols.glow;
      ctx.shadowBlur = isHighlight ? 22 : 12;
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI * 2);
      ctx.fillStyle = grad;
      ctx.fill();
      ctx.restore();

      // Crisp border ring
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r + (isHighlight ? 2.5 : 0.5), 0, Math.PI * 2);
      ctx.strokeStyle = isHighlight ? "#ffffff" : cols.ring;
      ctx.lineWidth = isHighlight ? 2.2 : 1.1;
      ctx.stroke();

      // Inner crisp vector icon
      drawNodeIcon(ctx, n.icon, n.x, n.y, n.r);

      // Node label + IP below circle
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.font = `700 ${n.kind === "host" ? 12.5 : 11}px "Inter", system-ui, sans-serif`;
      ctx.fillStyle = "#eef2ff";
      const label = n.name.length > 20 ? n.name.slice(0, 19) + "…" : n.name;
      ctx.fillText(label, n.x, n.y + n.r + 6);

      if (n.sub) {
        ctx.font = '10px "JetBrains Mono", monospace';
        ctx.fillStyle = n.kind === "network" ? "#e9d5ff" : "#7dd3fc";
        ctx.fillText(`${n.sub}${n.sub2 ? " " + n.sub2 : ""}`, n.x, n.y + n.r + 20);
      }

      ctx.restore();
    });

    ctx.restore();
    animFrame = requestAnimationFrame(render);
  }

  function showInspector(node) {
    const box = document.getElementById("netmap-inspector");
    if (!box) return;
    if (!node) {
      box.classList.add("hidden");
      return;
    }
    const rows = Object.entries(node.meta || {})
      .map(([k, v]) => `<div class="ni-row"><span class="ni-k">${escapeHtml(k)}</span><span class="ni-v mono">${escapeHtml(v)}</span></div>`)
      .join("");
    const actionBtn = node.kind === "container"
      ? `<button class="btn btn-primary btn-xs" id="ni-open-docker" style="margin-top:4px">Manage in Docker Fleet</button>`
      : "";
    box.innerHTML = `
      <div class="ni-head">
        <div>
          <div class="ni-title">${escapeHtml(node.name)}</div>
          <div class="ni-sub mono">${escapeHtml(node.sub || node.kind)}</div>
        </div>
        <button class="btn btn-ghost btn-xs" id="ni-close">&times;</button>
      </div>
      ${rows}
      ${actionBtn}`;
    box.classList.remove("hidden");
    document.getElementById("ni-close")?.addEventListener("click", () => {
      selectedId = null;
      showInspector(null);
    });
    document.getElementById("ni-open-docker")?.addEventListener("click", () => navigate("docker", true));
  }

  function startLoop() {
    if (!animFrame) animFrame = requestAnimationFrame(render);
  }

  function setData(data) {
    buildGraph(data);
    startLoop();
  }

  function init() {
    const canvas = document.getElementById("netmap-canvas");
    if (!canvas) return;

    canvas.addEventListener("pointerdown", (e) => {
      const rect = canvas.getBoundingClientRect();
      const wpt = screenToWorld(e.clientX - rect.left, e.clientY - rect.top, canvas);
      const hit = findNodeAt(wpt.x, wpt.y);
      canvas.setPointerCapture(e.pointerId);
      if (hit) {
        dragNode = hit;
        selectedId = hit.id;
        showInspector(hit);
      } else {
        isPanning = true;
        panStart = { x: e.clientX, y: e.clientY, cx: cam.x, cy: cam.y };
      }
    });

    canvas.addEventListener("pointermove", (e) => {
      const rect = canvas.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      if (dragNode) {
        const wpt = screenToWorld(sx, sy, canvas);
        dragNode.x = wpt.x;
        dragNode.y = wpt.y;
        return;
      }
      if (isPanning) {
        cam.x = panStart.cx + (e.clientX - panStart.x) / cam.zoom;
        cam.y = panStart.cy + (e.clientY - panStart.y) / cam.zoom;
        return;
      }
      const wpt = screenToWorld(sx, sy, canvas);
      const hit = findNodeAt(wpt.x, wpt.y);
      hoveredId = hit ? hit.id : null;
      canvas.style.cursor = hit ? "pointer" : "grab";
    });

    const endDrag = () => { dragNode = null; isPanning = false; };
    canvas.addEventListener("pointerup", endDrag);
    canvas.addEventListener("pointercancel", endDrag);

    canvas.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      cam.zoom = Math.max(0.3, Math.min(2.4, cam.zoom * factor));
    }, { passive: false });

    document.getElementById("btn-netmap-zoom-in")?.addEventListener("click", () => { cam.zoom = Math.min(2.4, cam.zoom * 1.18); });
    document.getElementById("btn-netmap-zoom-out")?.addEventListener("click", () => { cam.zoom = Math.max(0.3, cam.zoom * 0.84); });
    document.getElementById("btn-netmap-fit")?.addEventListener("click", () => fitView());

    document.getElementById("netmap-search")?.addEventListener("input", (e) => { searchQ = e.target.value; });
    document.getElementById("netmap-show-stopped")?.addEventListener("change", (e) => {
      showStopped = e.target.checked;
      if (rawData) buildGraph(rawData);
    });
    document.getElementById("netmap-show-lan")?.addEventListener("change", (e) => {
      showLan = e.target.checked;
      if (rawData) buildGraph(rawData);
    });
    document.getElementById("netmap-show-ports")?.addEventListener("change", (e) => {
      showPorts = e.target.checked;
      if (rawData) buildGraph(rawData);
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "network") {
        startLoop();
        if (nodes.length) setTimeout(fitView, 60);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", init);
  return { setData, fitView };
})();
