/* SENTINEL Security Watch */
(function () {
  const { api, escapeHtml, isPaused, toast } = window.Sentinel;

  let secData = null;
  let portsMode = "all";
  let eventsTab = "sentinel";

  function fmtTs(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleString([], {
      month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function renderPorts() {
    if (!secData) return;
    let list = (secData.ports || []).slice();
    if (portsMode === "lan") list = list.filter((p) => (p.scope || (p.exposed ? "lan" : "local")) === "lan");
    else if (portsMode === "vpn") list = list.filter((p) => p.scope === "vpn");
    else if (portsMode === "local") list = list.filter((p) => (p.scope || (p.exposed ? "lan" : "local")) === "local");

    const tbody = document.getElementById("sec-ports-body");
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="text-muted" style="text-align:center;padding:18px">No matching listening sockets.</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map((p) => {
        const sc = p.scope || (p.exposed ? "lan" : "local");
        const badgeCls = sc === "lan" ? "sec-warn" : sc === "vpn" ? "sec-fail" : "sec-pass";
        const badgeLbl = sc === "lan" ? "LAN" : sc === "vpn" ? "VPN" : "LOCAL";
        const procHtml = (p.process || "-").startsWith("docker:")
          ? `<span class="chip chip-blue mono">${escapeHtml(p.process)}</span>`
          : `<span class="mono text-muted">${escapeHtml(p.process || "-")}</span>`;
        return `
          <tr>
            <td class="mono">${escapeHtml(p.proto.toUpperCase())}</td>
            <td class="mono">${escapeHtml(p.address)}</td>
            <td class="mono ${sc === "lan" ? "text-pink" : "text-blue"}"><strong>${p.port}</strong></td>
            <td>${procHtml}</td>
            <td><span class="sec-badge ${badgeCls}">${badgeLbl}</span></td>
          </tr>`;
      })
      .join("");
  }

  function renderEvents() {
    if (!secData) return;
    const tbody = document.getElementById("sec-events-body");
    let rows = [];

    if (eventsTab === "sentinel") {
      rows = (secData.sentinel_auth?.events || []).map((e) => `
        <tr>
          <td class="mono">${fmtTs(e.ts)}</td>
          <td class="mono">${escapeHtml(e.username)} <span class="text-muted">(${escapeHtml(e.ip)})</span></td>
          <td><span class="sec-badge ${e.ok ? "sec-pass" : "sec-fail"}">${escapeHtml(e.event)}</span></td>
          <td class="text-muted">${escapeHtml(e.detail || "—")}</td>
        </tr>`);
    } else if (eventsTab === "ssh_fail") {
      rows = (secData.ssh?.recent_failed || []).map((e) => `
        <tr>
          <td class="mono">${escapeHtml(e.time)}</td>
          <td class="mono text-pink">${escapeHtml(e.ip)}</td>
          <td><span class="sec-badge sec-fail">FAILED</span></td>
          <td class="cmd-cell mono" title="${escapeHtml(e.message)}">${escapeHtml(e.message)}</td>
        </tr>`);
    } else if (eventsTab === "ssh_ok") {
      rows = (secData.ssh?.recent_accepted || []).map((e) => `
        <tr>
          <td class="mono">${escapeHtml(e.time)}</td>
          <td class="mono text-blue">${escapeHtml(e.user)}@${escapeHtml(e.ip)}</td>
          <td><span class="sec-badge sec-pass">${escapeHtml(e.method)}</span></td>
          <td class="text-muted">SSH login accepted</td>
        </tr>`);
    } else if (eventsTab === "sudo") {
      rows = (secData.ssh?.recent_sudo || []).map((e) => `
        <tr>
          <td class="mono">${escapeHtml(e.time)}</td>
          <td class="mono">${escapeHtml(e.user)}</td>
          <td><span class="sec-badge sec-warn">SUDO</span></td>
          <td class="cmd-cell mono" title="${escapeHtml(e.command)}">${escapeHtml(e.command)}</td>
        </tr>`);
    }

    tbody.innerHTML = rows.length
      ? rows.join("")
      : `<tr><td colspan="4" class="text-muted" style="text-align:center;padding:18px">No events recorded in this category.</td></tr>`;
  }

  function renderSecurity(data) {
    secData = data;
    const score = data.score ?? 0;
    const s = data.summary || {};

    document.getElementById("sec-kpi-score").textContent = `${score}/100`;
    document.getElementById("sec-score-bar").style.width = `${score}%`;
    document.getElementById("sec-grade-chip").textContent = score >= 85 ? "STRONG" : score >= 65 ? "MODERATE" : "AT RISK";
    document.getElementById("nav-sec-badge").textContent = `${score}`;

    document.getElementById("sec-kpi-ssh-fail").textContent = s.failed_ssh_24h ?? 0;
    document.getElementById("sec-kpi-sent-fail").textContent =
      `Sentinel sessions: ${s.sentinel_active_sessions ?? 0} · failed: ${s.sentinel_failed_logins ?? 0}`;

    document.getElementById("sec-kpi-ports-exp").textContent = s.exposed_ports ?? 0;
    document.getElementById("sec-kpi-ports-total").textContent = `${s.total_ports ?? 0} total`;
    document.getElementById("sec-kpi-sessions").textContent = `Active TTY/SSH sessions: ${s.active_ssh_sessions ?? 0}`;

    document.getElementById("sec-kpi-apt-sec").textContent = s.apt_security_updates ?? 0;
    document.getElementById("sec-kpi-apt-total").textContent = `${s.apt_total_updates ?? 0} pkgs`;
    document.getElementById("sec-kpi-fw").textContent =
      `UFW: ${data.firewall?.ufw || "?"} · Fail2ban: ${data.firewall?.fail2ban || "?"}`;

    // Checks
    document.getElementById("sec-checks-list").innerHTML = (data.checks || [])
      .map((c) => `
        <div class="sec-check-row">
          <div>
            <div style="font-weight:600;font-size:13px">${escapeHtml(c.title)}</div>
            <div class="card-sub">${escapeHtml(c.detail)}</div>
          </div>
          <span class="sec-badge sec-${escapeHtml(c.status)}">${escapeHtml(c.status)}</span>
        </div>`)
      .join("");

    // Top offending IPs
    const ips = data.ssh?.top_offending_ips || [];
    const ipsEl = document.getElementById("sec-top-ips");
    if (!ips.length) {
      ipsEl.innerHTML = `<div class="card-sub">${data.ssh?.journal_accessible === false ? "Journal access requires systemd-journal/adm group (re-run install.sh)." : "No repeated failed SSH source IPs detected in the last 24h."}</div>`;
    } else {
      ipsEl.innerHTML = ips
        .map((i) => `<div class="ip-row mono"><span>${escapeHtml(i.ip)}</span><span class="chip chip-pink">${i.count} fails</span></div>`)
        .join("");
    }

    // Active sessions
    const sess = data.active_sessions || [];
    document.getElementById("sec-active-sessions").innerHTML = sess.length
      ? sess.map((x) => `<div class="ip-row mono"><span><strong>${escapeHtml(x.user)}</strong> · ${escapeHtml(x.tty)}</span><span class="text-blue">${escapeHtml(x.from)} (${escapeHtml(x.since)})</span></div>`).join("")
      : `<div class="card-sub">No active interactive TTY/SSH sessions right now.</div>`;

    renderPorts();
    renderEvents();
  }

  async function fetchSecurity(silent = false) {
    try {
      const data = await api("/api/security");
      renderSecurity(data);
    } catch (err) {
      if (!silent) toast(`Security scan error: ${err.message}`, "error");
    }
  }

  function init() {
    document.getElementById("btn-sec-refresh").addEventListener("click", () => fetchSecurity(false));

    document.getElementById("sec-ports-filter").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      portsMode = btn.dataset.mode;
      document.querySelectorAll("#sec-ports-filter .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderPorts();
    });

    document.getElementById("sec-events-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      eventsTab = btn.dataset.tab;
      document.querySelectorAll("#sec-events-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderEvents();
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "security") fetchSecurity(true);
    });

    fetchSecurity(true);
    setInterval(() => {
      if (!isPaused() && window.Sentinel.getRoute() === "security") fetchSecurity(true);
    }, 15000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
