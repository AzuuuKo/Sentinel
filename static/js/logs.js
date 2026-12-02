/* SENTINEL Logs Visualizer */
(function () {
  const { api, escapeHtml, toast } = window.Sentinel;

  let sources = { journal_units: [], files: [], containers: [] };
  let sourceType = "journal";
  let sourceId = "_all";
  let levelFilter = "all";
  let searchQ = "";
  let lineLimit = 250;
  let lastEntries = [];
  let lastHist = [];
  let autoTimer = null;

  function drawHistogram(buckets) {
    const canvas = document.getElementById("chart-logs-hist");
    if (!canvas || !canvas.parentElement) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(260, canvas.parentElement.clientWidth);
    const height = Math.max(120, canvas.parentElement.clientHeight);
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const padL = 36, padR = 12, padT = 12, padB = 22;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    if (!buckets || !buckets.length) {
      ctx.fillStyle = "#64719c";
      ctx.font = '12px "JetBrains Mono", monospace';
      ctx.fillText("No log volume to display", padL, padT + plotH / 2);
      return;
    }

    const maxTot = Math.max(1, ...buckets.map((b) => b.total || 0));
    ctx.font = '10.5px "JetBrains Mono", monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let i = 0; i <= 2; i++) {
      const y = padT + plotH * (1 - i / 2);
      ctx.strokeStyle = "rgba(126, 148, 224, 0.12)";
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillStyle = "#64719c";
      ctx.fillText(String(Math.round((maxTot * i) / 2)), padL - 6, y);
    }

    const gap = 4;
    const barW = Math.max(4, (plotW - gap * (buckets.length - 1)) / buckets.length);
    buckets.forEach((b, idx) => {
      const x = padL + idx * (barW + gap);
      let curY = padT + plotH;

      const segs = [
        { val: b.info || 0, color: "#00d4ff" },
        { val: b.warn || 0, color: "#fbbf24" },
        { val: b.error || 0, color: "#ff2e97" },
      ];
      segs.forEach((s) => {
        if (s.val <= 0) return;
        const h = Math.max(2, (s.val / maxTot) * plotH);
        curY -= h;
        ctx.fillStyle = s.color;
        ctx.fillRect(x, curY, barW, h);
      });

      if (idx === 0 || idx === buckets.length - 1 || idx % 6 === 0) {
        ctx.fillStyle = "#64719c";
        ctx.textAlign = "center";
        ctx.fillText(b.label || "", x + barW / 2, height - 8);
      }
    });
  }

  function populateSourceSelect() {
    const sel = document.getElementById("logs-source-select");
    let list = [];
    if (sourceType === "journal") list = sources.journal_units || [];
    else if (sourceType === "file") list = sources.files || [];
    else list = sources.containers || [];

    if (!list.length) {
      sel.innerHTML = `<option value="">(no sources available)</option>`;
      sourceId = "";
      return;
    }

    sel.innerHTML = list
      .map((item) => {
        const extra = item.readable === false ? " [no read perm]" : "";
        return `<option value="${escapeHtml(item.id)}">${escapeHtml(item.label + extra)}</option>`;
      })
      .join("");

    if (!list.some((x) => x.id === sourceId)) {
      sourceId = list[0].id;
    }
    sel.value = sourceId;
  }

  function highlightText(raw, query) {
    const safe = escapeHtml(raw);
    if (!query) return safe;
    const esc = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return safe.replace(new RegExp(`(${esc})`, "gi"), "<mark>$1</mark>");
  }

  async function loadSources() {
    try {
      sources = await api("/api/logs/sources");
      populateSourceSelect();
    } catch {}
  }

  async function loadLogs() {
    if (!sourceId) {
      document.getElementById("logs-stream").innerHTML = `<div style="padding:20px" class="text-muted">Select a log source above.</div>`;
      return;
    }
    try {
      const qs = new URLSearchParams({
        type: sourceType,
        id: sourceId,
        lines: String(lineLimit),
        level: levelFilter,
        q: searchQ,
      });
      const data = await api(`/api/logs/query?${qs.toString()}`);
      lastEntries = data.entries || [];
      lastHist = data.histogram || [];

      const c = data.counts || {};
      document.getElementById("logs-kpi-total").textContent = c.total ?? 0;
      document.getElementById("logs-kpi-err").textContent = c.error ?? 0;
      document.getElementById("logs-kpi-warn").textContent = c.warn ?? 0;
      document.getElementById("logs-kpi-info").textContent = (c.info ?? 0) + (c.debug ?? 0);
      document.getElementById("logs-matched-chip").textContent = `${data.matched ?? 0} shown`;

      const noticeEl = document.getElementById("logs-notice");
      if (data.notice) {
        noticeEl.textContent = data.notice;
        noticeEl.classList.remove("hidden");
      } else {
        noticeEl.classList.add("hidden");
      }

      drawHistogram(lastHist);

      const streamEl = document.getElementById("logs-stream");
      if (!lastEntries.length) {
        streamEl.innerHTML = `<div style="padding:22px" class="text-muted">No matching log lines for this filter.</div>`;
        return;
      }

      streamEl.innerHTML = lastEntries
        .map((e) => {
          const lvl = e.level || "info";
          return `
            <div class="log-row lvl-${escapeHtml(lvl)}">
              <span class="log-ts">${escapeHtml(e.time || "-")}</span>
              <span class="log-lvl ${escapeHtml(lvl)}">${escapeHtml(lvl)}</span>
              <span class="log-unit" title="${escapeHtml(e.unit || "")}">${escapeHtml(e.unit || "-")}</span>
              <span class="log-msg">${highlightText(e.message || "", searchQ)}</span>
            </div>`;
        })
        .join("");
      streamEl.scrollTop = streamEl.scrollHeight;
    } catch (err) {
      toast(`Failed to load logs: ${err.message}`, "error");
    }
  }

  function exportLogs() {
    if (!lastEntries.length) {
      toast("No log lines to export", "error");
      return;
    }
    const text = lastEntries.map((e) => `${e.time} [${(e.level || "info").toUpperCase()}] ${e.unit}: ${e.message}`).join("\n");
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `sentinel-${sourceType}-${(sourceId || "logs").replace(/[^a-zA-Z0-9._-]/g, "_")}.log`;
    a.click();
    URL.revokeObjectURL(a.href);
    toast("Log file exported");
  }

  function init() {
    document.getElementById("logs-source-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      sourceType = btn.dataset.type;
      document.querySelectorAll("#logs-source-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      populateSourceSelect();
      loadLogs();
    });

    document.getElementById("logs-source-select").addEventListener("change", (e) => {
      sourceId = e.target.value;
      loadLogs();
    });

    document.getElementById("logs-level-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      levelFilter = btn.dataset.level;
      document.querySelectorAll("#logs-level-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      loadLogs();
    });

    let searchDeb = null;
    document.getElementById("logs-search").addEventListener("input", (e) => {
      searchQ = e.target.value.trim();
      clearTimeout(searchDeb);
      searchDeb = setTimeout(loadLogs, 220);
    });

    document.getElementById("logs-lines-select").addEventListener("change", (e) => {
      lineLimit = parseInt(e.target.value, 10) || 250;
      loadLogs();
    });

    document.getElementById("logs-live-toggle").addEventListener("change", (e) => {
      if (autoTimer) clearInterval(autoTimer);
      autoTimer = e.target.checked ? setInterval(() => {
        if (window.Sentinel.getRoute() === "logs") loadLogs();
      }, 3000) : null;
    });

    document.getElementById("btn-logs-reload").addEventListener("click", loadLogs);
    document.getElementById("btn-logs-download").addEventListener("click", exportLogs);

    window.addEventListener("resize", () => {
      if (window.Sentinel.getRoute() === "logs" && lastHist.length) drawHistogram(lastHist);
    });

    window.Sentinel.onRouteChange(async (route) => {
      if (route === "logs") {
        await loadSources();
        loadLogs();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
