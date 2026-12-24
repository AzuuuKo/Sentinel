/* SENTINEL Docker Fleet Manager */
(function () {
  const {
    api,
    copyText,
    escapeHtml,
    formatBytes,
    formatDuration,
    isPaused,
    openModal,
    closeModal,
    toast,
  } = window.Sentinel;

  let dockerState = { available: true, containers: [], summary: {}, engine: {}, host_ips: [], default_base_host: "", service_config: { base_host: "", overrides: {} } };
  let demoMode = false;
  let demoContainers = null;
  let filterStatus = "all";
  let searchQuery = "";
  let sortBy = "state";
  let viewMode = "cards";
  let lastFetchMs = Date.now();
  let logsRefreshTimer = null;
  let fetchInFlight = false;
  let lastHostOptionsSig = "";
  const busyContainers = new Map(); // id -> action label

  const EXT_LINK_ICON = `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path><polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line></svg>`;

  function isIpOrLocalhost(host) {
    if (!host) return false;
    const h = host.toLowerCase();
    if (h === "localhost" || h === "127.0.0.1" || h === "::1") return true;
    return /^\d{1,3}(\.\d{1,3}){3}$/.test(h);
  }

  function shouldUseProxyForLocal() {
    const saved = dockerState.service_config?.base_host || "";
    if (saved === "__proxy__") return true;
    if (saved) return false;
    // Auto mode: when accessing Sentinel via a domain (e.g. sentinel.example.com at school),
    // automatically route local-only services through Sentinel's authenticated reverse proxy!
    const cur = window.location.hostname || "";
    return Boolean(cur) && !isIpOrLocalhost(cur);
  }

  function resolveBaseHost() {
    const saved = dockerState.service_config?.base_host || "";
    if (saved === "__browser__") return window.location.hostname || "localhost";
    if (saved && saved !== "__proxy__") return saved;
    const cur = window.location.hostname || "";
    if (isIpOrLocalhost(cur)) return cur;
    return dockerState.default_base_host || cur || "localhost";
  }

  function resolveCandidateUrl(cand) {
    if (!cand) return null;
    if (cand.url) return cand.url;
    if (!cand.port) return null;
    const scheme = cand.scheme || "http";
    const host = resolveBaseHost();
    const port = Number(cand.port);
    const defaultPort = (scheme === "http" && port === 80) || (scheme === "https" && port === 443);
    const path = cand.path || "";
    return `${scheme}://${host}${defaultPort ? "" : `:${port}`}${path}`;
  }

  function resolveWebUiUrl(c) {
    if (!c || c.web_ui_hidden || !c.web_ui) return null;
    // Custom override, Docker label, or public Cloudflare Tunnel URL always takes precedence
    if (c.web_ui.url) return c.web_ui.url;
    // Local-only port-based service: use Sentinel authenticated proxy when remote / proxy mode
    if (shouldUseProxyForLocal() && c.proxy_url) {
      return c.proxy_url;
    }
    return resolveCandidateUrl(c.web_ui);
  }

  function formatUrlShort(url) {
    if (!url) return "";
    if (url.startsWith("/svc/")) return url;
    return url.replace(/^https?:\/\//i, "").replace(/\/$/, "");
  }

  function renderHostSelector() {
    const sel = document.getElementById("docker-service-host");
    if (!sel) return;
    const hostIps = dockerState.host_ips || [];
    const saved = dockerState.service_config?.base_host || "";
    const curHost = window.location.hostname || "localhost";
    const autoLabel = isIpOrLocalhost(curHost)
      ? `UI Mode: Auto (${curHost})`
      : `UI Mode: Auto (Proxy / Public)`;

    const options = [
      { value: "", label: autoLabel },
      { value: "__proxy__", label: "Sentinel Proxy (no VPN)" },
    ];
    hostIps.forEach((h) => {
      const tag = h.kind === "vpn" ? "VPN" : "LAN";
      options.push({ value: h.ip, label: `${tag} · ${h.ip} (${h.iface})` });
    });
    options.push({ value: "__browser__", label: `Browser (${curHost})` });
    if (saved && !options.some((o) => o.value === saved)) {
      options.push({ value: saved, label: `Custom · ${saved}` });
    }

    const sig = JSON.stringify(options);
    if (sig !== lastHostOptionsSig) {
      lastHostOptionsSig = sig;
      sel.innerHTML = options
        .map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`)
        .join("");
    }
    if (sel.value !== saved) {
      sel.value = saved;
    }
  }

  const ACTION_PAST = {
    start: "started",
    stop: "stopped",
    restart: "restarted",
    pause: "paused",
    unpause: "unpaused",
    remove: "removed",
  };
  const ACTION_PROGRESS = {
    start: "Starting",
    stop: "Stopping",
    restart: "Restarting",
    pause: "Pausing",
    unpause: "Unpausing",
    remove: "Removing",
  };

  function buildDemoFleet() {
    const now = Math.floor(Date.now() / 1000);
    return [
      {
        id: "7f9c4e12a8b19c4d0e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d",
        short_id: "7f9c4e12a8b1",
        name: "sentinel-gateway",
        image: "nginx:1.27-alpine",
        command: "nginx -g 'daemon off;'",
        state: "running",
        status: "Up 4 days (healthy)",
        health: "healthy",
        created: now - 86400 * 12,
        started_at: now - (86400 * 4 + 3600 * 6 + 420),
        lifetime_seconds: 86400 * 4 + 3600 * 6 + 420,
        age_seconds: 86400 * 12,
        exit_code: 0,
        restart_count: 0,
        restart_policy: "unless-stopped",
        ports: ["80->80/tcp", "443->443/tcp"],
        web_ui: { url: null, scheme: "http", port: 80, path: "", source: "port" },
        web_ui_candidates: [
          { url: null, scheme: "http", port: 80, path: "", source: "port" },
          { url: null, scheme: "https", port: 443, path: "", source: "port" },
        ],
        web_ui_hidden: false,
        web_ui_custom: false,
        networks: [{ name: "edge_net", ip: "172.20.0.10" }],
        mounts_count: 3,
        cpu_percent: 2.4,
        mem_used: 48 * 1024 * 1024,
        mem_limit: 512 * 1024 * 1024,
        mem_percent: 9.4,
      },
      {
        id: "3a81d0f9b4c21e7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a",
        short_id: "3a81d0f9b4c2",
        name: "postgres-primary",
        image: "postgres:16-alpine",
        command: "docker-entrypoint.sh postgres",
        state: "running",
        status: "Up 11 days (healthy)",
        health: "healthy",
        created: now - 86400 * 30,
        started_at: now - (86400 * 11 + 7200),
        lifetime_seconds: 86400 * 11 + 7200,
        age_seconds: 86400 * 30,
        exit_code: 0,
        restart_count: 1,
        restart_policy: "always",
        ports: ["127.0.0.1:5432->5432/tcp"],
        networks: [{ name: "backend_net", ip: "172.21.0.4" }],
        mounts_count: 2,
        cpu_percent: 8.7,
        mem_used: 412 * 1024 * 1024,
        mem_limit: 2048 * 1024 * 1024,
        mem_percent: 20.1,
      },
      {
        id: "c1b5e9a4d2f80123456789abcdef0123456789abcdef0123456789abcdef0123",
        short_id: "c1b5e9a4d2f8",
        name: "redis-telemetry-cache",
        image: "redis:7.4-alpine",
        command: "redis-server --appendonly yes",
        state: "paused",
        status: "Up 19 hours (Paused)",
        health: "",
        created: now - 86400 * 5,
        started_at: now - 3600 * 19,
        lifetime_seconds: 3600 * 19,
        age_seconds: 86400 * 5,
        exit_code: 0,
        restart_count: 0,
        restart_policy: "unless-stopped",
        ports: ["6379/tcp"],
        networks: [{ name: "backend_net", ip: "172.21.0.9" }],
        mounts_count: 1,
        cpu_percent: 0.0,
        mem_used: 34 * 1024 * 1024,
        mem_limit: 512 * 1024 * 1024,
        mem_percent: 6.6,
      },
      {
        id: "9e42b7c1f0a899887766554433221100ffeeddccbbaa99887766554433221100",
        short_id: "9e42b7c1f0a8",
        name: "nightly-backup-worker",
        image: "alpine/restic:0.17",
        command: "/usr/local/bin/backup.sh",
        state: "exited",
        status: "Exited (0) 6 hours ago",
        health: "",
        created: now - 86400 * 2,
        started_at: now - 3600 * 7,
        lifetime_seconds: 86400 * 2,
        age_seconds: 86400 * 2,
        exit_code: 0,
        restart_count: 0,
        restart_policy: "no",
        ports: [],
        networks: [{ name: "bridge", ip: "" }],
        mounts_count: 4,
        cpu_percent: 0.0,
        mem_used: 0,
        mem_limit: 0,
        mem_percent: 0.0,
      },
    ];
  }

  function computeSummary(containers, engineImages = 0) {
    let running = 0, paused = 0, stopped = 0;
    containers.forEach((c) => {
      if (c.state === "running") running++;
      else if (c.state === "paused") paused++;
      else stopped++;
    });
    return { total: containers.length, running, paused, stopped, images: engineImages };
  }

  function stateOrder(st) {
    if (st === "running") return 0;
    if (st === "restarting") return 1;
    if (st === "paused") return 2;
    if (st === "created") return 3;
    return 4;
  }

  function statusClass(state) {
    if (state === "running") return "st-running";
    if (state === "paused" || state === "restarting") return "st-paused";
    if (state === "created") return "st-created";
    return "st-exited";
  }

  function liveLifetimeSeconds(c) {
    const elapsedSinceFetch = Math.max(0, Math.floor((Date.now() - lastFetchMs) / 1000));
    if (c.state === "running") {
      return (c.lifetime_seconds || 0) + elapsedSinceFetch;
    }
    return c.lifetime_seconds || 0;
  }

  function getFilteredContainers() {
    const q = searchQuery.trim().toLowerCase();
    let list = (dockerState.containers || []).slice();

    if (filterStatus !== "all") {
      list = list.filter((c) => {
        if (filterStatus === "running") return c.state === "running";
        if (filterStatus === "paused") return c.state === "paused";
        return c.state !== "running" && c.state !== "paused";
      });
    }

    if (q) {
      list = list.filter(
        (c) =>
          (c.name || "").toLowerCase().includes(q) ||
          (c.id || "").toLowerCase().includes(q) ||
          (c.image || "").toLowerCase().includes(q) ||
          (c.ports || []).some((p) => p.toLowerCase().includes(q)) ||
          (resolveWebUiUrl(c) || "").toLowerCase().includes(q) ||
          (c.state || "").toLowerCase().includes(q)
      );
    }

    list.sort((a, b) => {
      if (sortBy === "name") return (a.name || "").localeCompare(b.name || "");
      if (sortBy === "lifetime") return (b.lifetime_seconds || 0) - (a.lifetime_seconds || 0);
      if (sortBy === "cpu") return (b.cpu_percent || 0) - (a.cpu_percent || 0);
      if (sortBy === "mem") return (b.mem_used || 0) - (a.mem_used || 0);
      const sd = stateOrder(a.state) - stateOrder(b.state);
      return sd !== 0 ? sd : (a.name || "").localeCompare(b.name || "");
    });
    return list;
  }

  function renderActionButtons(c, compact = false) {
    const cls = "btn btn-xs";
    const isRunning = c.state === "running";
    const isPausedState = c.state === "paused";
    const busyAct = busyContainers.get(c.id);
    const dis = busyAct ? "disabled" : "";
    const nAttr = `data-id="${escapeHtml(c.id)}" data-name="${escapeHtml(c.name)}"`;
    const btns = [];

    const lbl = (act, text) => (busyAct === act ? `${ACTION_PROGRESS[act] || "Working"}...` : text);
    const webUrl = resolveWebUiUrl(c);

    if (isRunning && webUrl) {
      btns.push(
        `<a class="${cls} btn-open-ui" href="${escapeHtml(webUrl)}" target="_blank" rel="noopener noreferrer" title="Open Web UI: ${escapeHtml(webUrl)}">${EXT_LINK_ICON}<span>Open UI</span></a>`
      );
    }

    if (!isRunning && !isPausedState) {
      btns.push(`<button class="${cls} btn-blue" data-act="start" ${nAttr} ${dis}>${lbl("start", "Start")}</button>`);
    }
    if (isRunning) {
      btns.push(`<button class="${cls} btn-ghost" data-act="stop" ${nAttr} ${dis}>${lbl("stop", "Stop")}</button>`);
      btns.push(`<button class="${cls} btn-ghost" data-act="restart" ${nAttr} ${dis}>${lbl("restart", "Restart")}</button>`);
      btns.push(`<button class="${cls} btn-ghost" data-act="pause" ${nAttr} ${dis}>${lbl("pause", "Pause")}</button>`);
      if (!demoMode) {
        btns.push(`<button class="${cls} btn-primary" data-act="shell" ${nAttr} ${dis}>Shell</button>`);
      }
    }
    if (isPausedState) {
      btns.push(`<button class="${cls} btn-blue" data-act="unpause" ${nAttr} ${dis}>${lbl("unpause", "Unpause")}</button>`);
      btns.push(`<button class="${cls} btn-ghost" data-act="stop" ${nAttr} ${dis}>${lbl("stop", "Stop")}</button>`);
    }
    btns.push(`<button class="${cls} btn-ghost" data-act="logs" ${nAttr}>Logs</button>`);
    btns.push(`<button class="${cls} btn-ghost" data-act="inspect" ${nAttr}>Inspect</button>`);
    if (!demoMode) {
      const urlTitle = webUrl ? `Configure Web UI URL (${webUrl})` : "Configure Web UI URL";
      btns.push(`<button class="${cls} btn-ghost" data-act="edit-url" ${nAttr} title="${escapeHtml(urlTitle)}">URL</button>`);
    }
    btns.push(`<button class="${cls} btn-danger" data-act="remove" ${nAttr} ${dis}>${lbl("remove", "Remove")}</button>`);
    return btns.join("");
  }

  function renderDocker() {
    const diagEl = document.getElementById("docker-diagnostic");
    const demoBanner = document.getElementById("docker-demo-banner");

    if (demoMode) {
      diagEl.classList.add("hidden");
      demoBanner.classList.remove("hidden");
    } else if (!dockerState.available) {
      demoBanner.classList.add("hidden");
      diagEl.classList.remove("hidden");
      document.getElementById("docker-diag-msg").textContent = dockerState.error || "Cannot reach Docker daemon.";
      document.getElementById("docker-diag-hint").textContent = dockerState.hint || "";
    } else {
      diagEl.classList.add("hidden");
      demoBanner.classList.add("hidden");
    }

    const summary = dockerState.summary || computeSummary(dockerState.containers || []);
    document.getElementById("dk-total").textContent = summary.total ?? 0;
    document.getElementById("dk-running").textContent = summary.running ?? 0;
    document.getElementById("dk-stopped").textContent = summary.stopped ?? 0;
    document.getElementById("dk-paused").textContent = summary.paused ?? 0;
    document.getElementById("dk-images").textContent = summary.images ?? 0;
    document.getElementById("dk-engine-ver").textContent =
      dockerState.engine?.version ? `v${dockerState.engine.version}` : demoMode ? "DEMO" : "Docker";
    document.getElementById("nav-docker-badge").textContent = String(summary.running ?? 0);
    renderHostSelector();

    const list = getFilteredContainers();
    const cardsWrap = document.getElementById("docker-cards-view");
    const tableWrap = document.getElementById("docker-table-view");
    const emptyEl = document.getElementById("docker-empty");

    if (list.length === 0) {
      cardsWrap.innerHTML = "";
      document.getElementById("docker-table-body").innerHTML = "";
      cardsWrap.classList.add("hidden");
      tableWrap.classList.add("hidden");
      emptyEl.classList.remove("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    cardsWrap.classList.toggle("hidden", viewMode !== "cards");
    tableWrap.classList.toggle("hidden", viewMode !== "table");

    if (viewMode === "cards") {
      cardsWrap.innerHTML = list
        .map((c) => {
          const lifeStr = c.state === "running"
            ? `Up ${formatDuration(liveLifetimeSeconds(c))}`
            : c.status || formatDuration(c.age_seconds);
          const healthTag = c.health
            ? `<span class="c-tag ${c.health === "healthy" ? "c-tag-health" : "c-tag-unhealthy"}">${escapeHtml(c.health)}</span>`
            : "";
          const webUrl = c.state === "running" ? resolveWebUiUrl(c) : null;
          const isProxied = Boolean(webUrl && webUrl.startsWith("/svc/"));
          const viaPart = c.web_ui?.via ? `via ${c.web_ui.via}` : "";
          const suffixParts = [isProxied ? "proxy" : "", viaPart].filter(Boolean);
          const urlSuffix = suffixParts.length ? ` · ${suffixParts.join(" · ")}` : "";
          const urlTag = webUrl
            ? `<a class="c-tag c-tag-url" href="${escapeHtml(webUrl)}" target="_blank" rel="noopener noreferrer" title="Open ${escapeHtml(webUrl)}">&#8599; ${escapeHtml(formatUrlShort(webUrl))}${escapeHtml(urlSuffix)}</a>`
            : "";
          const portTags = (c.ports || [])
            .slice(0, 4)
            .map((p) => `<span class="c-tag c-tag-port">${escapeHtml(p)}</span>`)
            .join("");
          const netTags = (c.networks || [])
            .slice(0, 2)
            .map((n) => `<span class="c-tag">${escapeHtml(n.name)}${n.ip ? ` · ${escapeHtml(n.ip)}` : ""}</span>`)
            .join("");
          const restartTag = c.restart_policy
            ? `<span class="c-tag">restart:${escapeHtml(c.restart_policy)}${c.restart_count ? ` (${c.restart_count})` : ""}</span>`
            : "";
          const mountTag = c.mounts_count ? `<span class="c-tag">${c.mounts_count} mounts</span>` : "";

          return `
            <article class="card container-card state-${escapeHtml(c.state)}">
              <div class="c-head">
                <div class="c-title-wrap">
                  <div class="c-name" title="${escapeHtml(c.name)}">${escapeHtml(c.name)}</div>
                  <div class="c-image mono" title="${escapeHtml(c.image)}">${escapeHtml(c.image)}</div>
                </div>
                <span class="status-pill ${statusClass(c.state)}">${escapeHtml(c.state)}</span>
              </div>

              <div class="c-meta-grid">
                <div class="c-meta-box">
                  <span class="c-meta-label">Container ID</span>
                  <span class="c-meta-val mono id-copy" data-copy-id="${escapeHtml(c.id)}" data-copy-name="${escapeHtml(c.name)}" title="Click to copy full ID">${escapeHtml(c.short_id)}</span>
                </div>
                <div class="c-meta-box">
                  <span class="c-meta-label">Lifetime</span>
                  <span class="c-meta-val mono" data-lifetime-id="${escapeHtml(c.id)}">${escapeHtml(lifeStr)}</span>
                </div>
              </div>

              <div class="c-metrics">
                <div>
                  <div class="c-metric-row mono">
                    <span>CPU</span>
                    <span class="text-pink">${(c.cpu_percent || 0).toFixed(1)}%</span>
                  </div>
                  <div class="progress-track">
                    <div class="progress-fill fill-pink" style="width:${Math.min(100, c.cpu_percent || 0)}%"></div>
                  </div>
                </div>
                <div>
                  <div class="c-metric-row mono">
                    <span>RAM</span>
                    <span class="text-blue">${c.mem_used ? formatBytes(c.mem_used) : `${(c.mem_percent || 0).toFixed(1)}%`}</span>
                  </div>
                  <div class="progress-track">
                    <div class="progress-fill fill-blue" style="width:${Math.min(100, c.mem_percent || 0)}%"></div>
                  </div>
                </div>
              </div>

              <div class="c-tags">
                ${urlTag}${healthTag}${portTags}${netTags}${restartTag}${mountTag}
              </div>

              <div class="c-actions">
                ${renderActionButtons(c)}
              </div>
            </article>`;
        })
        .join("");
    } else {
      document.getElementById("docker-table-body").innerHTML = list
        .map((c) => {
          const lifeStr = c.state === "running"
            ? `Up ${formatDuration(liveLifetimeSeconds(c))}`
            : c.status || formatDuration(c.age_seconds);
          const portsNet = [
            ...(c.ports || []).slice(0, 2),
            ...(c.networks || []).map((n) => (n.ip ? `${n.name} (${n.ip})` : n.name)).slice(0, 1),
          ].join(", ") || "—";

          return `
            <tr>
              <td>
                <div><strong>${escapeHtml(c.name)}</strong></div>
                <div class="text-muted mono" style="font-size:11px">${escapeHtml(c.image)}</div>
              </td>
              <td class="mono"><span class="id-copy" data-copy-id="${escapeHtml(c.id)}" data-copy-name="${escapeHtml(c.name)}" title="Copy full ID">${escapeHtml(c.short_id)}</span></td>
              <td><span class="status-pill ${statusClass(c.state)}">${escapeHtml(c.state)}</span></td>
              <td class="mono" data-lifetime-id="${escapeHtml(c.id)}">${escapeHtml(lifeStr)}</td>
              <td class="mono">
                <span class="text-pink">${(c.cpu_percent || 0).toFixed(1)}%</span>
                <span class="text-muted">/</span>
                <span class="text-blue">${c.mem_used ? formatBytes(c.mem_used) : `${(c.mem_percent || 0).toFixed(1)}%`}</span>
              </td>
              <td class="mono" style="font-size:11.5px;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${escapeHtml(portsNet)}">${escapeHtml(portsNet)}</td>
              <td><div style="display:flex;gap:5px;flex-wrap:wrap">${renderActionButtons(c, true)}</div></td>
            </tr>`;
        })
        .join("");
    }
  }

  async function fetchContainers(silent = false) {
    if (demoMode) {
      if (!demoContainers) demoContainers = buildDemoFleet();
      dockerState = {
        available: true,
        engine: { version: "29.10-demo", images: 9 },
        summary: computeSummary(demoContainers, 9),
        containers: demoContainers,
      };
      lastFetchMs = Date.now();
      renderDocker();
      return;
    }

    if (fetchInFlight) return;
    fetchInFlight = true;
    const refreshBtn = document.getElementById("btn-docker-refresh");
    if (!silent && refreshBtn) {
      refreshBtn.disabled = true;
      refreshBtn.textContent = "Refreshing...";
    }
    try {
      const data = await api("/api/docker/containers");
      dockerState = data;
      lastFetchMs = Date.now();
      renderDocker();
    } catch (err) {
      if (!silent) toast(`Docker error: ${err.message}`, "error");
    } finally {
      fetchInFlight = false;
      if (refreshBtn) {
        refreshBtn.disabled = false;
        refreshBtn.textContent = "Refresh";
      }
    }
  }

  async function runAction(id, name, action, force = false) {
    const label = name || id.slice(0, 12);
    const past = ACTION_PAST[action] || `${action}ed`;
    const prog = ACTION_PROGRESS[action] || `Running ${action} on`;

    if (demoMode) {
      const idx = demoContainers.findIndex((c) => c.id === id);
      if (idx === -1) return;
      const c = demoContainers[idx];
      if (action === "remove") {
        demoContainers.splice(idx, 1);
      } else if (action === "start" || action === "restart") {
        c.state = "running";
        c.status = "Up 1 second";
        c.lifetime_seconds = 1;
        c.cpu_percent = +(Math.random() * 5 + 0.5).toFixed(1);
      } else if (action === "stop") {
        c.state = "exited";
        c.status = "Exited (0) just now";
        c.cpu_percent = 0;
      } else if (action === "pause") {
        c.state = "paused";
        c.status = "Paused";
        c.cpu_percent = 0;
      } else if (action === "unpause") {
        c.state = "running";
        c.status = "Up resumed";
      }
      toast(`[Demo] Container "${label}" ${past}`);
      fetchContainers();
      return;
    }

    if (busyContainers.has(id)) return;
    busyContainers.set(id, action);
    renderDocker();
    toast(`${prog} "${label}"...`);

    try {
      const res = await api(`/api/docker/containers/${encodeURIComponent(id)}/${action}`, {
        method: "POST",
        body: JSON.stringify({ force }),
      });
      busyContainers.delete(id);
      if (res.docker) {
        dockerState = res.docker;
        lastFetchMs = Date.now();
        renderDocker();
      } else {
        await fetchContainers(true);
      }
      toast(`Container "${label}" ${past}`);
    } catch (err) {
      busyContainers.delete(id);
      renderDocker();
      toast(`Failed to ${action} "${label}": ${err.message}`, "error");
    }
  }

  function confirmRemove(id, name) {
    openModal({
      title: `Remove Container`,
      sub: `${name} (${id.slice(0, 12)})`,
      bodyHtml: `
        <p style="margin-top:0">Are you sure you want to permanently remove container <strong class="text-pink">${escapeHtml(name)}</strong>?</p>
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;color:var(--text-secondary)">
          <input type="checkbox" id="chk-force-remove" />
          Force remove even if currently running (<code class="mono">docker rm -f</code>)
        </label>`,
      footerHtml: `
        <button class="btn btn-ghost btn-sm" id="btn-cancel-rm">Cancel</button>
        <button class="btn btn-danger btn-sm" id="btn-confirm-rm">Remove Container</button>`,
    });
    document.getElementById("btn-cancel-rm").addEventListener("click", closeModal);
    document.getElementById("btn-confirm-rm").addEventListener("click", () => {
      const force = document.getElementById("chk-force-remove").checked;
      closeModal();
      runAction(id, name, "remove", force);
    });
  }

  async function openLogsModal(id, name) {
    let tail = 200;
    let rawLogs = "";

    const renderLogBody = () => {
      const q = (document.getElementById("logs-filter-input")?.value || "").trim().toLowerCase();
      const lines = rawLogs.split("\n");
      const filtered = q ? lines.filter((l) => l.toLowerCase().includes(q)) : lines;
      const viewer = document.getElementById("docker-log-viewer");
      if (viewer) {
        viewer.textContent = filtered.join("\n") || "(no matching log lines)";
        viewer.scrollTop = viewer.scrollHeight;
      }
    };

    const loadLogs = async () => {
      if (demoMode) {
        const nowIso = new Date().toISOString();
        rawLogs = [
          `${nowIso} [INFO] ${name}: service worker ready`,
          `${nowIso} [INFO] Healthcheck probe passed (200 OK in 4ms)`,
          `${nowIso} [INFO] Connected to internal overlay network`,
          `${nowIso} [DEBUG] Telemetry heartbeat emitted`,
        ].join("\n");
        renderLogBody();
        return;
      }
      try {
        const data = await api(`/api/docker/containers/${encodeURIComponent(id)}/logs?tail=${tail}`);
        rawLogs = data.logs || "(empty log output)";
        renderLogBody();
      } catch (err) {
        rawLogs = `Error fetching logs: ${err.message}`;
        renderLogBody();
      }
    };

    openModal({
      title: `Logs — ${name}`,
      sub: id.slice(0, 12),
      headerActionsHtml: `
        <select id="logs-tail-select" class="select select-sm">
          <option value="100">Tail 100</option>
          <option value="200" selected>Tail 200</option>
          <option value="500">Tail 500</option>
          <option value="1000">Tail 1000</option>
        </select>
        <button class="btn btn-ghost btn-xs" id="btn-logs-copy">Copy</button>
        <button class="btn btn-blue btn-xs" id="btn-logs-refresh">Refresh</button>`,
      bodyHtml: `
        <div style="margin-bottom:10px;display:flex;gap:10px;align-items:center">
          <input type="search" id="logs-filter-input" class="input input-sm" style="flex:1" placeholder="Filter log lines..." />
          <label style="font-size:12px;color:var(--text-secondary);display:flex;align-items:center;gap:6px;cursor:pointer">
            <input type="checkbox" id="logs-auto-refresh" /> Auto-refresh (3s)
          </label>
        </div>
        <pre class="log-viewer mono" id="docker-log-viewer">Loading logs...</pre>`,
    });

    document.getElementById("logs-tail-select").addEventListener("change", (e) => {
      tail = parseInt(e.target.value, 10) || 200;
      loadLogs();
    });
    document.getElementById("logs-filter-input").addEventListener("input", renderLogBody);
    document.getElementById("btn-logs-refresh").addEventListener("click", loadLogs);
    document.getElementById("btn-logs-copy").addEventListener("click", () => copyText(rawLogs, "Logs copied"));
    document.getElementById("logs-auto-refresh").addEventListener("change", (e) => {
      if (logsRefreshTimer) clearInterval(logsRefreshTimer);
      logsRefreshTimer = e.target.checked ? setInterval(loadLogs, 3000) : null;
    });

    loadLogs();
  }

  async function openInspectModal(id, name) {
    openModal({
      title: `Inspect — ${name}`,
      sub: id,
      bodyHtml: `<div class="text-muted mono">Loading container metadata...</div>`,
    });

    let inspectObj = null;
    if (demoMode) {
      inspectObj = demoContainers.find((c) => c.id === id) || {};
    } else {
      try {
        const res = await api(`/api/docker/containers/${encodeURIComponent(id)}/inspect`);
        inspectObj = res.inspect || {};
      } catch (err) {
        document.getElementById("modal-body").innerHTML = `<div class="text-pink">Failed to inspect: ${escapeHtml(err.message)}</div>`;
        return;
      }
    }

    const cfg = inspectObj.Config || {};
    const st = inspectObj.State || {};
    const mounts = inspectObj.Mounts || [];
    const envList = cfg.Env || [];

    const summaryCards = `
      <div class="inspect-grid">
        <div class="c-meta-box"><span class="c-meta-label">Image</span><span class="c-meta-val mono">${escapeHtml(cfg.Image || inspectObj.image || "—")}</span></div>
        <div class="c-meta-box"><span class="c-meta-label">Status</span><span class="c-meta-val mono">${escapeHtml(st.Status || inspectObj.state || "—")}</span></div>
        <div class="c-meta-box"><span class="c-meta-label">Created</span><span class="c-meta-val mono">${escapeHtml(inspectObj.Created || "—")}</span></div>
        <div class="c-meta-box"><span class="c-meta-label">Started At</span><span class="c-meta-val mono">${escapeHtml(st.StartedAt || "—")}</span></div>
      </div>
      ${envList.length ? `<div style="margin-bottom:12px"><div class="c-meta-label" style="margin-bottom:6px">Environment Variables (${envList.length})</div><pre class="log-viewer mono" style="max-height:140px">${escapeHtml(envList.join("\n"))}</pre></div>` : ""}
      ${mounts.length ? `<div style="margin-bottom:12px"><div class="c-meta-label" style="margin-bottom:6px">Mounts (${mounts.length})</div><pre class="log-viewer mono" style="max-height:130px">${escapeHtml(mounts.map((m) => `${m.Type || "mount"}: ${m.Source} -> ${m.Destination} (${m.RW ? "rw" : "ro"})`).join("\n"))}</pre></div>` : ""}
      <div class="c-meta-label" style="margin-bottom:6px">Raw JSON</div>
      <pre class="log-viewer mono" style="max-height:280px">${escapeHtml(JSON.stringify(inspectObj, null, 2))}</pre>`;

    document.getElementById("modal-body").innerHTML = summaryCards;
  }

  function openUrlConfigModal(id, name) {
    const c = (dockerState.containers || []).find((x) => x.id === id || x.name === name);
    if (!c) return;

    const currentUrl = resolveWebUiUrl(c) || "";
    const isCustom = Boolean(c.web_ui_custom);
    const isHidden = Boolean(c.web_ui_hidden);
    const savedOverrideUrl = dockerState.service_config?.overrides?.[c.name]?.url || "";
    const candidates = (c.web_ui_candidates || [])
      .map((cand) => {
        const u = resolveCandidateUrl(cand);
        if (!u) return null;
        const srcLabel =
          cand.source === "proxy" ? "Sentinel Proxy (no VPN)" :
          cand.source === "tunnel" ? "Tunnel HTTPS" :
          cand.source === "shared_network" ? `Shared net (${cand.via || "parent"})` :
          cand.source === "host_env" ? "Host network" :
          cand.source === "label" ? "Docker label" : "Direct port";
        return { url: u, srcLabel };
      })
      .filter(Boolean);

    const candHtml = candidates.length
      ? `<div style="margin-bottom:14px">
           <div class="c-meta-label" style="margin-bottom:6px">Auto-detected endpoints (click to fill)</div>
           <div class="url-cand-list">
             ${candidates
               .map(
                 (item) =>
                   `<button type="button" class="url-cand-chip mono" data-cand-url="${escapeHtml(item.url)}"><span class="url-cand-src">${escapeHtml(item.srcLabel)}</span><span>${escapeHtml(item.url)}</span></button>`
               )
               .join("")}
           </div>
         </div>`
      : `<p class="text-muted" style="margin:0 0 12px;font-size:12px">No web interface was auto-detected for this container. Enter a custom URL below to enable the Open UI button.</p>`;

    openModal({
      title: `Service Web UI — ${c.name}`,
      sub: isCustom ? "Custom URL override" : isHidden ? "Button hidden" : (currentUrl ? `Auto-detected: ${currentUrl}` : "Not configured"),
      bodyHtml: `
        ${candHtml}
        <div style="margin-bottom:12px">
          <label class="c-meta-label" for="dk-url-input" style="margin-bottom:6px">Custom Web UI URL</label>
          <input type="text" id="dk-url-input" class="input mono" style="width:100%" value="${escapeHtml(savedOverrideUrl || currentUrl)}" placeholder="/svc/radarr/ or https://service.example.com" />
          <div class="text-muted" style="font-size:11.5px;margin-top:5px">Enter any <code class="mono">/svc/...</code> Sentinel proxy path, <code class="mono">http://</code>, or <code class="mono">https://</code> address. Saved per container name.</div>
        </div>
        <label class="inline-check">
          <input type="checkbox" id="dk-url-hidden" ${isHidden ? "checked" : ""} />
          Hide the "Open UI" button for this container
        </label>`,
      footerHtml: `
        ${(isCustom || isHidden) ? `<button class="btn btn-ghost btn-sm" id="btn-dk-url-reset" style="margin-right:auto">Reset to Auto</button>` : ""}
        <button class="btn btn-ghost btn-sm" id="btn-dk-url-cancel">Cancel</button>
        <button class="btn btn-blue btn-sm" id="btn-dk-url-save">Save URL</button>`,
    });

    const inputEl = document.getElementById("dk-url-input");
    const hiddenEl = document.getElementById("dk-url-hidden");

    document.querySelectorAll(".url-cand-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        inputEl.value = chip.dataset.candUrl || "";
        hiddenEl.checked = false;
        inputEl.focus();
      });
    });

    const savePayload = async (payload, okMsg) => {
      try {
        const res = await api("/api/docker/service-urls", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        if (res.docker) {
          dockerState = res.docker;
          lastFetchMs = Date.now();
        }
        closeModal();
        renderDocker();
        toast(okMsg);
      } catch (err) {
        toast(`Failed to save URL: ${err.message}`, "error");
      }
    };

    document.getElementById("btn-dk-url-cancel")?.addEventListener("click", closeModal);
    document.getElementById("btn-dk-url-reset")?.addEventListener("click", () => {
      savePayload({ container: c.name, reset: true }, `Reset Web UI URL for "${c.name}" to auto`);
    });
    document.getElementById("btn-dk-url-save")?.addEventListener("click", () => {
      if (hiddenEl.checked) {
        savePayload({ container: c.name, hidden: true }, `Hidden Open UI button for "${c.name}"`);
        return;
      }
      const urlVal = (inputEl.value || "").trim();
      if (!urlVal) {
        savePayload({ container: c.name, reset: true }, `Cleared custom URL for "${c.name}"`);
        return;
      }
      savePayload({ container: c.name, url: urlVal }, `Saved Web UI URL for "${c.name}"`);
    });
  }

  function handleContainerClick(e) {
    const copyEl = e.target.closest("[data-copy-id]");
    if (copyEl) {
      const cname = copyEl.dataset.copyName;
      copyText(copyEl.dataset.copyId, cname ? `Copied full ID for "${cname}"` : "Full container ID copied");
      return;
    }

    const btn = e.target.closest("[data-act]");
    if (!btn) return;
    const act = btn.dataset.act;
    const id = btn.dataset.id;
    const name = btn.dataset.name || id.slice(0, 12);

    if (act === "remove") confirmRemove(id, name);
    else if (act === "logs") openLogsModal(id, name);
    else if (act === "inspect") openInspectModal(id, name);
    else if (act === "edit-url") openUrlConfigModal(id, name);
    else if (act === "shell") window.SentinelTerminal?.openContainerShell(id, name);
    else runAction(id, name, act);
  }

  function tickLifetimes() {
    if (window.Sentinel.getRoute() !== "docker") return;
    (dockerState.containers || []).forEach((c) => {
      if (c.state !== "running") return;
      document.querySelectorAll(`[data-lifetime-id="${c.id}"]`).forEach((el) => {
        el.textContent = `Up ${formatDuration(liveLifetimeSeconds(c))}`;
      });
    });
  }

  function init() {
    document.getElementById("docker-cards-view").addEventListener("click", handleContainerClick);
    document.getElementById("docker-table-body").addEventListener("click", handleContainerClick);

    document.getElementById("docker-search").addEventListener("input", (e) => {
      searchQuery = e.target.value;
      renderDocker();
    });

    document.getElementById("docker-filter-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      filterStatus = btn.dataset.filter;
      document.querySelectorAll("#docker-filter-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderDocker();
    });

    document.getElementById("docker-sort").addEventListener("change", (e) => {
      sortBy = e.target.value;
      renderDocker();
    });

    document.getElementById("docker-service-host")?.addEventListener("change", async (e) => {
      const baseHost = e.target.value;
      if (demoMode) {
        dockerState.service_config = { ...(dockerState.service_config || {}), base_host: baseHost };
        renderDocker();
        return;
      }
      try {
        const res = await api("/api/docker/service-urls", {
          method: "POST",
          body: JSON.stringify({ base_host: baseHost }),
        });
        if (res.docker) {
          dockerState = res.docker;
          lastFetchMs = Date.now();
        } else {
          dockerState.service_config = { ...(dockerState.service_config || {}), base_host: baseHost };
        }
        renderDocker();
        const modeMsg =
          baseHost === "__proxy__" ? "Service UI mode set to Sentinel Proxy (no VPN)" :
          baseHost === "__browser__" ? `Service UI host set to ${window.location.hostname}` :
          baseHost ? `Service UI host set to ${baseHost}` :
          "Service UI mode set to Auto";
        toast(modeMsg);
      } catch (err) {
        toast(`Failed to update UI host: ${err.message}`, "error");
      }
    });

    document.getElementById("docker-view-toggle").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      viewMode = btn.dataset.view;
      document.querySelectorAll("#docker-view-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderDocker();
    });

    document.getElementById("btn-docker-refresh").addEventListener("click", () => fetchContainers(false));
    document.getElementById("btn-docker-retry").addEventListener("click", () => {
      demoMode = false;
      fetchContainers(false);
    });
    document.getElementById("btn-docker-demo").addEventListener("click", () => {
      demoMode = true;
      fetchContainers(false);
      toast("Loaded interactive demo Docker fleet");
    });
    document.getElementById("btn-docker-exit-demo").addEventListener("click", () => {
      demoMode = false;
      fetchContainers(false);
    });

    document.addEventListener("sentinel:modal-closed", () => {
      if (logsRefreshTimer) {
        clearInterval(logsRefreshTimer);
        logsRefreshTimer = null;
      }
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "docker") fetchContainers(true);
    });

    fetchContainers(true);
    setInterval(() => {
      if (!isPaused() && !demoMode && window.Sentinel.getRoute() === "docker") {
        fetchContainers(true);
      }
    }, 5000);
    setInterval(tickLifetimes, 1000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
