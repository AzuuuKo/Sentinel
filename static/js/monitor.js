/* SENTINEL System Monitor Page */
(function () {
  const { api, escapeHtml, formatBytes, formatDuration, formatRate, isPaused } = window.Sentinel;

  let latestData = null;
  let ioChartMode = "net"; // "net" | "disk"
  let procSearch = "";
  let procSort = "cpu";
  let pollTimer = null;

  function drawDualChart(canvasId, seriesA, seriesB, opts) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const parent = canvas.parentElement;
    if (!parent) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(260, parent.clientWidth);
    const height = Math.max(180, parent.clientHeight);
    if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const padL = 52;
    const padR = 14;
    const padT = 14;
    const padB = 24;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    const maxVal = opts.fixedMax || Math.max(1024, ...seriesA, ...seriesB) * 1.18;

    // Horizontal grid lines & Y labels
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    const steps = 4;
    for (let i = 0; i <= steps; i++) {
      const ratio = i / steps;
      const y = padT + plotH * (1 - ratio);
      ctx.strokeStyle = "rgba(126, 148, 224, 0.12)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();

      ctx.fillStyle = "#64719c";
      const val = maxVal * ratio;
      ctx.fillText(opts.formatY(val), padL - 8, y);
    }

    const count = Math.max(seriesA.length, seriesB.length);
    if (count < 2) return;

    function plotLine(data, strokeColor, fillTop, fillBottom) {
      const pts = data.map((v, idx) => {
        const x = padL + (idx / Math.max(1, count - 1)) * plotW;
        const clamped = Math.max(0, Math.min(maxVal, v || 0));
        const y = padT + plotH * (1 - clamped / maxVal);
        return { x, y };
      });

      // Area gradient
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, fillTop);
      grad.addColorStop(1, fillBottom);

      ctx.beginPath();
      ctx.moveTo(pts[0].x, padT + plotH);
      pts.forEach((p) => ctx.lineTo(p.x, p.y));
      ctx.lineTo(pts[pts.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      // Glowing stroke
      ctx.save();
      ctx.beginPath();
      pts.forEach((p, idx) => (idx === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.strokeStyle = strokeColor;
      ctx.lineWidth = 2.2;
      ctx.shadowColor = strokeColor;
      ctx.shadowBlur = 10;
      ctx.stroke();
      ctx.restore();

      // Latest point dot
      const last = pts[pts.length - 1];
      ctx.beginPath();
      ctx.arc(last.x, last.y, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = strokeColor;
      ctx.fill();
    }

    plotLine(seriesB, opts.colorB, opts.fillBTop, "rgba(0, 212, 255, 0.0)");
    plotLine(seriesA, opts.colorA, opts.fillATop, "rgba(255, 46, 151, 0.0)");

    // Bottom legend hint
    ctx.textAlign = "left";
    ctx.fillStyle = "#64719c";
    ctx.fillText(`-${Math.round(count * 1.5)}s`, padL, height - 8);
    ctx.textAlign = "right";
    ctx.fillText("now", width - padR, height - 8);
  }

  function coreColor(pct) {
    if (pct >= 80) return "linear-gradient(90deg, #ff2e97, #ff476f)";
    if (pct >= 45) return "linear-gradient(90deg, #a855f7, #ff2e97)";
    return "linear-gradient(90deg, #3b82f6, #00d4ff)";
  }

  function renderMonitor(data) {
    latestData = data;
    const { system, cpu, memory, disks, disk_io, network, thermals, history } = data;

    // Sidebar & Topbar live values
    document.getElementById("sidebar-hostname").textContent = system.hostname || "localhost";
    document.getElementById("sidebar-os").textContent = system.os || "Linux";
    document.getElementById("sidebar-kernel").textContent = `${system.kernel} (${system.arch})`;

    document.getElementById("nav-cpu-badge").textContent = `${Math.round(cpu.percent)}%`;
    document.getElementById("top-cpu").textContent = `${cpu.percent.toFixed(1)}%`;
    document.getElementById("top-ram").textContent = `${memory.percent.toFixed(1)}%`;
    document.getElementById("top-load").textContent = `${system.loadavg["1m"].toFixed(2)}`;

    // Hero KPIs
    document.getElementById("kpi-cpu-cores").textContent = `${system.cpu_count} cores`;
    document.getElementById("kpi-cpu-pct").textContent = `${cpu.percent.toFixed(1)}%`;
    document.getElementById("kpi-cpu-usr").textContent = `${cpu.user.toFixed(1)}%`;
    document.getElementById("kpi-cpu-sys").textContent = `${cpu.system.toFixed(1)}%`;
    document.getElementById("kpi-cpu-iow").textContent = `${cpu.iowait.toFixed(1)}%`;
    document.getElementById("kpi-cpu-bar").style.width = `${Math.min(100, cpu.percent)}%`;

    document.getElementById("kpi-mem-pct").textContent = `${memory.percent.toFixed(1)}%`;
    document.getElementById("kpi-mem-used").textContent = `${formatBytes(memory.used)} / ${formatBytes(memory.total)}`;
    document.getElementById("kpi-mem-cache").textContent = formatBytes(memory.cached);
    document.getElementById("kpi-mem-swap").textContent =
      memory.swap_total > 0 ? `SWAP ${memory.swap_percent.toFixed(0)}%` : "NO SWAP";
    document.getElementById("kpi-mem-bar").style.width = `${Math.min(100, memory.percent)}%`;

    document.getElementById("kpi-net-ifaces").textContent = `${network.interfaces.length} ifaces`;
    document.getElementById("kpi-net-rx").textContent = formatRate(network.rx_rate);
    document.getElementById("kpi-net-tx").textContent = formatRate(network.tx_rate);
    document.getElementById("kpi-disk-io-mini").textContent =
      `DISK I/O: R ${formatRate(disk_io.read_rate)} · W ${formatRate(disk_io.write_rate)}`;

    document.getElementById("kpi-uptime").textContent = formatDuration(system.uptime);
    document.getElementById("kpi-tasks").textContent = `${system.loadavg.tasks} tasks`;
    document.getElementById("kpi-load-1").textContent = system.loadavg["1m"].toFixed(2);
    document.getElementById("kpi-load-5").textContent = system.loadavg["5m"].toFixed(2);
    document.getElementById("kpi-load-15").textContent = system.loadavg["15m"].toFixed(2);

    // Charts
    drawDualChart(
      "chart-cpu-mem",
      history.map((h) => h.cpu),
      history.map((h) => h.mem),
      {
        fixedMax: 100,
        colorA: "#ff2e97",
        fillATop: "rgba(255, 46, 151, 0.28)",
        colorB: "#00d4ff",
        fillBTop: "rgba(0, 212, 255, 0.22)",
        formatY: (v) => `${Math.round(v)}%`,
      }
    );

    renderIoChart(history);

    // CPU Cores
    document.getElementById("cpu-model-label").textContent = system.cpu_model || "CPU";
    document.getElementById("cpu-mhz-chip").textContent = system.cpu_mhz ? `${system.cpu_mhz} MHz` : `${system.cpu_count}T`;
    const coresEl = document.getElementById("cores-grid");
    const coreList = cpu.cores || [];
    coresEl.classList.toggle("cores-compact", coreList.length <= 4);
    coresEl.innerHTML = coreList
      .map((c) => {
        const pct = Math.min(100, c.percent || 0);
        const stateLbl = pct >= 80 ? "HEAVY" : pct >= 40 ? "ACTIVE" : "NOMINAL";
        return `
          <div class="core-tile">
            <div class="core-head mono">
              <span class="core-name">CORE ${c.id}</span>
              <span class="core-state text-muted">${stateLbl}</span>
            </div>
            <div class="core-val-big mono ${pct >= 70 ? "text-pink" : "text-blue"}">${pct.toFixed(1)}%</div>
            <div class="core-bar">
              <div class="core-bar-fill" style="width:${pct}%;background:${coreColor(pct)}"></div>
            </div>
          </div>`;
      })
      .join("");

    // Stacked CPU breakdown bar (User / System / IOwait / Idle)
    const splitEl = document.getElementById("cpu-split-bar");
    if (splitEl) {
      const u = Math.max(0, cpu.user || 0);
      const s = Math.max(0, cpu.system || 0);
      const w = Math.max(0, cpu.iowait || 0);
      const id = Math.max(0, 100 - u - s - w);
      splitEl.innerHTML = `
        <div class="cpu-split-legend mono">
          <span><i class="dot dot-pink"></i>User ${u.toFixed(1)}%</span>
          <span><i class="dot" style="background:var(--violet)"></i>System ${s.toFixed(1)}%</span>
          <span><i class="dot" style="background:var(--amber)"></i>I/O Wait ${w.toFixed(1)}%</span>
          <span><i class="dot dot-blue"></i>Idle ${id.toFixed(1)}%</span>
        </div>
        <div class="cpu-split-track">
          <div style="width:${u}%;background:var(--pink)"></div>
          <div style="width:${s}%;background:var(--violet)"></div>
          <div style="width:${w}%;background:var(--amber)"></div>
          <div style="width:${id}%;background:rgba(0,212,255,0.2)"></div>
        </div>`;
    }

    // Thermals
    const thermalEl = document.getElementById("thermal-strip");
    if (thermals && thermals.length > 0) {
      thermalEl.innerHTML = thermals
        .map((t) => {
          const cls = t.temp_c >= 75 ? "temp-hot" : t.temp_c >= 55 ? "temp-warm" : "temp-cool";
          return `
            <div class="thermal-pill">
              <span class="text-muted">${escapeHtml(t.label)}</span>
              <span class="thermal-temp mono ${cls}">${t.temp_c.toFixed(1)}°C</span>
            </div>`;
        })
        .join("");
    } else {
      thermalEl.innerHTML = `<span class="card-sub">No thermal sensors exposed in /sys/class/thermal</span>`;
    }

    // Disks
    const disksEl = document.getElementById("disks-list");
    if (disks && disks.length > 0) {
      disksEl.innerHTML = disks
        .map((d) => {
          const barClass = d.percent >= 85 ? "fill-pink" : "fill-blue";
          return `
            <div class="disk-item">
              <div class="disk-top">
                <span class="disk-mount mono">${escapeHtml(d.mountpoint)} <span class="disk-meta">(${escapeHtml(d.fstype)})</span></span>
                <span class="mono ${d.percent >= 85 ? "text-pink" : "text-blue"}">${d.percent.toFixed(1)}%</span>
              </div>
              <div class="progress-track">
                <div class="progress-fill ${barClass}" style="width:${Math.min(100, d.percent)}%"></div>
              </div>
              <div class="disk-top" style="margin-top:5px;margin-bottom:0">
                <span class="disk-meta mono">${escapeHtml(d.device)}</span>
                <span class="disk-meta mono">${formatBytes(d.used)} / ${formatBytes(d.total)} (${formatBytes(d.available)} free)</span>
              </div>
            </div>`;
        })
        .join("");
    } else {
      disksEl.innerHTML = `<div class="card-sub">No block filesystems detected.</div>`;
    }

    // Network interfaces table
    const netBody = document.getElementById("net-ifaces-body");
    netBody.innerHTML = (network.interfaces || [])
      .map(
        (iface) => `
        <tr>
          <td class="mono"><strong>${escapeHtml(iface.name)}</strong></td>
          <td class="mono text-blue">${formatRate(iface.rx_rate)}</td>
          <td class="mono text-pink">${formatRate(iface.tx_rate)}</td>
          <td class="mono">${formatBytes(iface.rx_bytes)}</td>
          <td class="mono">${formatBytes(iface.tx_bytes)}</td>
          <td class="mono ${iface.rx_errs + iface.tx_errs > 0 ? "text-pink" : "text-muted"}">${iface.rx_errs}/${iface.tx_errs}</td>
        </tr>`
      )
      .join("");

    renderProcesses();
  }

  function renderIoChart(history) {
    if (!history) return;
    if (ioChartMode === "net") {
      document.getElementById("io-chart-title").textContent = "Network Throughput";
      document.getElementById("io-chart-sub").textContent = "Real-time RX (blue) / TX (pink) stream";
      drawDualChart(
        "chart-io",
        history.map((h) => h.net_tx),
        history.map((h) => h.net_rx),
        {
          colorA: "#ff2e97",
          fillATop: "rgba(255, 46, 151, 0.25)",
          colorB: "#00d4ff",
          fillBTop: "rgba(0, 212, 255, 0.25)",
          formatY: (v) => formatRate(v),
        }
      );
    } else {
      document.getElementById("io-chart-title").textContent = "Disk I/O Throughput";
      document.getElementById("io-chart-sub").textContent = "Real-time Read (blue) / Write (pink) stream";
      drawDualChart(
        "chart-io",
        history.map((h) => h.disk_w),
        history.map((h) => h.disk_r),
        {
          colorA: "#ff2e97",
          fillATop: "rgba(255, 46, 151, 0.25)",
          colorB: "#00d4ff",
          fillBTop: "rgba(0, 212, 255, 0.25)",
          formatY: (v) => formatRate(v),
        }
      );
    }
  }

  function renderProcesses() {
    if (!latestData) return;
    const q = procSearch.trim().toLowerCase();
    let list = (latestData.processes || []).slice();
    if (q) {
      list = list.filter(
        (p) =>
          String(p.pid).includes(q) ||
          (p.user || "").toLowerCase().includes(q) ||
          (p.name || "").toLowerCase().includes(q) ||
          (p.cmd || "").toLowerCase().includes(q)
      );
    }
    list.sort((a, b) => {
      if (procSort === "mem") return b.mem - a.mem;
      if (procSort === "rss") return b.rss - a.rss;
      if (procSort === "pid") return a.pid - b.pid;
      return b.cpu - a.cpu;
    });

    const tbody = document.getElementById("proc-body");
    tbody.innerHTML = list
      .map(
        (p) => `
        <tr>
          <td class="mono text-muted">${p.pid}</td>
          <td class="mono">${escapeHtml(p.user)}</td>
          <td class="mono ${p.cpu >= 25 ? "text-pink" : "text-blue"}">${p.cpu.toFixed(1)}%</td>
          <td class="mono">${p.mem.toFixed(1)}%</td>
          <td class="mono">${formatBytes(p.rss)}</td>
          <td><span class="chip chip-neutral mono">${escapeHtml(p.state)}</span></td>
          <td class="cmd-cell mono" title="${escapeHtml(p.cmd)}">${escapeHtml(p.cmd)}</td>
        </tr>`
      )
      .join("");
  }

  async function poll() {
    if (isPaused()) return;
    try {
      const data = await api("/api/system");
      renderMonitor(data);
    } catch {
      // Quietly retry on next interval
    }
  }

  function init() {
    document.getElementById("io-chart-toggle").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      ioChartMode = btn.dataset.mode;
      document.querySelectorAll("#io-chart-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (latestData) renderIoChart(latestData.history);
    });

    document.getElementById("proc-search").addEventListener("input", (e) => {
      procSearch = e.target.value;
      renderProcesses();
    });

    document.getElementById("proc-sort").addEventListener("change", (e) => {
      procSort = e.target.value;
      renderProcesses();
    });

    window.addEventListener("resize", () => {
      if (latestData && window.Sentinel.getRoute() === "monitor") {
        renderMonitor(latestData);
      }
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "monitor" && latestData) {
        requestAnimationFrame(() => renderMonitor(latestData));
      }
    });

    poll();
    pollTimer = setInterval(poll, 1500);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
