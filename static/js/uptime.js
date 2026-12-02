/* SENTINEL Service Availability & Uptime Monitor */
(function () {
  const { api, escapeHtml, formatDuration, isPaused, openModal, closeModal, toast } = window.Sentinel;

  let uptimeData = { summary: {}, monitors: [], outages: [] };

  function fmtTs(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleString([], {
      month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function statePill(state) {
    if (state === "up") return `<span class="status-pill st-running">UP</span>`;
    if (state === "down") return `<span class="status-pill st-exited">DOWN</span>`;
    if (state === "paused") return `<span class="status-pill st-paused">PAUSED</span>`;
    return `<span class="status-pill st-created">PENDING</span>`;
  }

  function renderHeartbeatStrip(beats) {
    const totalSlots = 45;
    const pad = Math.max(0, totalSlots - (beats || []).length);
    const maxLat = Math.max(50, ...(beats || []).map((b) => b.latency_ms || 0));
    const bars = [];
    for (let i = 0; i < pad; i++) {
      bars.push(`<span class="hb-bar empty" title="No sample yet"></span>`);
    }
    (beats || []).slice(-totalSlots).forEach((b) => {
      const h = b.ok ? Math.max(28, Math.min(100, Math.round(((b.latency_ms || 10) / maxLat) * 100))) : 100;
      const tip = `${fmtTs(b.ts)} · ${b.ok ? `HTTP ${b.status_code} · ${b.latency_ms}ms` : `DOWN (${b.error || b.status_code})`}`;
      bars.push(`<span class="hb-bar ${b.ok ? "ok" : "fail"}" style="height:${h}%" title="${escapeHtml(tip)}"></span>`);
    });
    return `<div class="hb-strip">${bars.join("")}</div>`;
  }

  function renderUptime() {
    const s = uptimeData.summary || {};
    document.getElementById("up-kpi-up").textContent = s.up ?? 0;
    document.getElementById("up-kpi-down").textContent = s.down ?? 0;
    document.getElementById("up-kpi-lat").textContent = `${s.avg_ms ?? 0} ms`;
    document.getElementById("up-kpi-inc").textContent = s.ongoing_outages ?? 0;
    document.getElementById("up-kpi-total").textContent = `${s.total ?? 0} monitors`;

    const badge = document.getElementById("nav-uptime-badge");
    if (badge) {
      if ((s.down ?? 0) > 0) {
        badge.textContent = `${s.down} DOWN`;
        badge.className = "nav-badge badge-pink";
      } else {
        badge.textContent = `${s.up ?? 0}/${s.total ?? 0}`;
        badge.className = "nav-badge badge-blue";
      }
    }

    const grid = document.getElementById("uptime-monitors-grid");
    const monitors = uptimeData.monitors || [];
    if (!monitors.length) {
      grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1"><div class="empty-title">No HTTP/HTTPS monitors yet</div><p class="empty-sub">Click "+ Add Service Monitor" to start tracking availability, latency, TLS expiry &amp; outages.</p></div>`;
    } else {
      grid.innerHTML = monitors
        .map((m) => {
          const last = m.last_check;
          const latText = last ? `${last.latency_ms} ms` : "—";
          const codeText = last ? (last.status_code ? `HTTP ${last.status_code}` : "ERR") : "—";
          const tlsTag = m.tls_days !== null && m.tls_days !== undefined
            ? `<span class="c-tag ${m.tls_days <= 14 ? "c-tag-unhealthy" : "c-tag-health"}">TLS ${m.tls_days}d</span>`
            : "";
          return `
            <article class="card uptime-card up-${escapeHtml(m.state)}">
              <div class="c-head">
                <div class="c-title-wrap">
                  <div class="c-name">${escapeHtml(m.name)}</div>
                  <div class="c-image mono"><a href="${escapeHtml(m.url)}" target="_blank" rel="noopener" style="color:var(--blue);text-decoration:none">${escapeHtml(m.url)}</a></div>
                </div>
                ${statePill(m.state)}
              </div>

              ${renderHeartbeatStrip(m.heartbeats)}

              <div class="c-meta-grid">
                <div class="c-meta-box">
                  <span class="c-meta-label">Uptime</span>
                  <span class="c-meta-val mono ${m.uptime_percent < 99 ? "text-pink" : "text-blue"}">${m.uptime_percent.toFixed(2)}%</span>
                </div>
                <div class="c-meta-box">
                  <span class="c-meta-label">Response (Avg)</span>
                  <span class="c-meta-val mono">${latText} <span class="text-muted">(${m.avg_ms}ms)</span></span>
                </div>
              </div>

              <div class="c-tags">
                <span class="c-tag c-tag-port">${escapeHtml(m.method)} · ${codeText}</span>
                <span class="c-tag">every ${m.interval}s</span>
                <span class="c-tag">min ${m.min_ms} / max ${m.max_ms} ms</span>
                ${tlsTag}
                ${m.outages_count ? `<span class="c-tag c-tag-unhealthy">${m.outages_count} outage(s)</span>` : ""}
              </div>
              ${last && !last.ok && last.error ? `<div class="notice-bar mono" style="padding:6px 10px">${escapeHtml(last.error)}</div>` : ""}

              <div class="c-actions">
                <button class="btn btn-xs btn-blue" data-up-act="check" data-id="${escapeHtml(m.id)}">Check Now</button>
                <button class="btn btn-xs btn-ghost" data-up-act="toggle" data-id="${escapeHtml(m.id)}">${m.enabled ? "Pause" : "Resume"}</button>
                <button class="btn btn-xs btn-ghost" data-up-act="edit" data-id="${escapeHtml(m.id)}">Edit</button>
                <button class="btn btn-xs btn-danger" data-up-act="delete" data-id="${escapeHtml(m.id)}">Delete</button>
              </div>
            </article>`;
        })
        .join("");
    }

    const tbody = document.getElementById("uptime-outages-body");
    const outages = uptimeData.outages || [];
    if (!outages.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;padding:22px">No service interruptions recorded — 100% clean timeline.</td></tr>`;
    } else {
      tbody.innerHTML = outages
        .map((o) => `
          <tr>
            <td>${o.ongoing ? `<span class="status-pill st-exited">ONGOING</span>` : `<span class="status-pill st-running">RESOLVED</span>`}</td>
            <td><strong>${escapeHtml(o.monitor_name)}</strong><div class="text-muted mono" style="font-size:11px">${escapeHtml(o.url)}</div></td>
            <td class="mono">${fmtTs(o.started_at)}</td>
            <td class="mono">${o.ended_at ? fmtTs(o.ended_at) : "—"}</td>
            <td class="mono ${o.ongoing ? "text-pink" : "text-blue"}">${formatDuration(o.duration_sec)}</td>
            <td class="mono text-muted">${escapeHtml(o.reason || "-")}</td>
          </tr>`)
        .join("");
    }
  }

  function openMonitorModal(existing = null) {
    const isEdit = Boolean(existing);
    openModal({
      title: isEdit ? `Edit Monitor — ${existing.name}` : "Add HTTP / HTTPS Service Monitor",
      sub: "Probes endpoint status, response latency, TLS expiry & outage history",
      bodyHtml: `
        <form id="uptime-form" style="display:flex;flex-direction:column;gap:12px">
          <div>
            <label class="c-meta-label" style="margin-bottom:5px">Service Name</label>
            <input id="uf-name" class="input" style="width:100%" required placeholder="e.g. Jellyfin, Vaultwarden, My Website" value="${escapeHtml(existing?.name || "")}" />
          </div>
          <div>
            <label class="c-meta-label" style="margin-bottom:5px">Endpoint URL (http:// or https://)</label>
            <input id="uf-url" class="input mono" style="width:100%" type="url" required placeholder="https://example.com" value="${escapeHtml(existing?.url || "")}" />
          </div>
          <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:10px">
            <div>
              <label class="c-meta-label" style="margin-bottom:5px">Method</label>
              <select id="uf-method" class="select" style="width:100%">
                <option value="GET" ${(existing?.method || "GET") === "GET" ? "selected" : ""}>GET</option>
                <option value="HEAD" ${existing?.method === "HEAD" ? "selected" : ""}>HEAD</option>
              </select>
            </div>
            <div>
              <label class="c-meta-label" style="margin-bottom:5px">Interval (sec)</label>
              <input id="uf-interval" class="input mono" style="width:100%" type="number" min="15" max="3600" value="${existing?.interval ?? 60}" />
            </div>
            <div>
              <label class="c-meta-label" style="margin-bottom:5px">Timeout (sec)</label>
              <input id="uf-timeout" class="input mono" style="width:100%" type="number" min="2" max="30" value="${existing?.timeout ?? 8}" />
            </div>
          </div>
          <label class="inline-check">
            <input type="checkbox" id="uf-tls" ${existing?.verify_tls !== false ? "checked" : ""} />
            Verify HTTPS TLS certificate
          </label>
        </form>`,
      footerHtml: `
        <button class="btn btn-ghost btn-sm" id="uf-cancel">Cancel</button>
        <button class="btn btn-primary btn-sm" id="uf-save">${isEdit ? "Save Changes" : "Add & Probe Now"}</button>`,
    });

    document.getElementById("uf-cancel").addEventListener("click", closeModal);
    document.getElementById("uf-save").addEventListener("click", async () => {
      const payload = {
        name: document.getElementById("uf-name").value.trim(),
        url: document.getElementById("uf-url").value.trim(),
        method: document.getElementById("uf-method").value,
        interval: parseInt(document.getElementById("uf-interval").value, 10) || 60,
        timeout: parseInt(document.getElementById("uf-timeout").value, 10) || 8,
        verify_tls: document.getElementById("uf-tls").checked,
      };
      try {
        const res = isEdit
          ? await api(`/api/uptime/monitors/${encodeURIComponent(existing.id)}`, { method: "PUT", body: JSON.stringify(payload) })
          : await api("/api/uptime/monitors", { method: "POST", body: JSON.stringify(payload) });
        uptimeData = res.uptime;
        closeModal();
        renderUptime();
        toast(isEdit ? "Monitor updated" : "Monitor added & probed");
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function fetchUptime(silent = false) {
    try {
      uptimeData = await api("/api/uptime");
      renderUptime();
    } catch (err) {
      if (!silent) toast(`Uptime error: ${err.message}`, "error");
    }
  }

  function init() {
    document.getElementById("btn-uptime-add").addEventListener("click", () => openMonitorModal(null));
    document.getElementById("btn-uptime-refresh").addEventListener("click", () => fetchUptime(false));

    document.getElementById("uptime-monitors-grid").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-up-act]");
      if (!btn) return;
      const act = btn.dataset.upAct;
      const id = btn.dataset.id;
      const mon = (uptimeData.monitors || []).find((m) => m.id === id);
      if (!mon) return;

      if (act === "edit") {
        openMonitorModal(mon);
      } else if (act === "check") {
        btn.disabled = true;
        try {
          const res = await api(`/api/uptime/monitors/${encodeURIComponent(id)}/check`, { method: "POST" });
          uptimeData = res.uptime;
          renderUptime();
          toast(`${mon.name}: ${res.probe.ok ? `UP (${res.probe.latency_ms}ms)` : `DOWN (${res.probe.error})`}`, res.probe.ok ? "info" : "error");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          btn.disabled = false;
        }
      } else if (act === "toggle") {
        try {
          const res = await api(`/api/uptime/monitors/${encodeURIComponent(id)}`, {
            method: "PUT",
            body: JSON.stringify({ enabled: !mon.enabled }),
          });
          uptimeData = res.uptime;
          renderUptime();
          toast(mon.enabled ? `Paused ${mon.name}` : `Resumed ${mon.name}`);
        } catch (err) {
          toast(err.message, "error");
        }
      } else if (act === "delete") {
        try {
          const res = await api(`/api/uptime/monitors/${encodeURIComponent(id)}`, { method: "DELETE" });
          uptimeData = res.uptime;
          renderUptime();
          toast(`Deleted monitor ${mon.name}`);
        } catch (err) {
          toast(err.message, "error");
        }
      }
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "uptime") fetchUptime(true);
    });

    fetchUptime(true);
    setInterval(() => {
      if (!isPaused()) fetchUptime(true);
    }, 10000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
