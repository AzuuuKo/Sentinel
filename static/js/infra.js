/* SENTINEL Infrastructure Suite: Updates, Hardware, Network Map, Connections & Backups */
(function () {
  const { api, escapeHtml, formatBytes, navigate, openModal, closeModal, toast } = window.Sentinel;

  /* ======================= 1. UPDATE MANAGER ======================= */
  let updData = null;
  let updTab = "upgradable";
  let updQuery = "";
  const updBusyPkgs = new Set();

  function renderUpdates() {
    if (!updData) return;
    const s = updData.summary || {};
    document.getElementById("upd-kpi-inst").textContent = s.installed_count ?? 0;
    document.getElementById("upd-kpi-pend").textContent = s.upgradable_count ?? 0;
    document.getElementById("upd-kpi-sec").textContent = s.security_count ?? 0;
    document.getElementById("upd-kpi-imgs").textContent = s.docker_images_count ?? 0;
    document.getElementById("upd-kernel-chip").textContent = s.kernel || "linux";
    document.getElementById("upd-reboot-chip").textContent = s.reboot_required ? "REBOOT REQ" : "APT";

    const upAllBtn = document.getElementById("btn-upd-upgrade-all");
    if (upAllBtn) {
      const pend = s.upgradable_count ?? 0;
      upAllBtn.disabled = pend === 0 || updBusyPkgs.has("__all__");
      upAllBtn.textContent = updBusyPkgs.has("__all__") ? "Upgrading All..." : `Upgrade All (${pend})`;
    }

    const navUpd = document.getElementById("nav-updates-badge");
    if (navUpd) {
      const cnt = s.upgradable_count ?? 0;
      navUpd.textContent = String(cnt);
      navUpd.classList.toggle("hidden", cnt === 0);
    }

    const h = updData.history || {};
    const aptDate = h.apt_last_check ? new Date(h.apt_last_check * 1000).toLocaleString() : "unknown";
    const dkDate = h.docker_update_last_run || "n/a";
    document.getElementById("upd-last-check").textContent = `APT lists: ${aptDate} · Docker auto-update: ${dkDate}`;
    document.getElementById("btn-upd-docker-term").classList.toggle("hidden", !h.has_docker_update_script);

    document.getElementById("upd-key-versions").innerHTML = (updData.key_versions || [])
      .map((kv) => `<div class="ver-pill"><span class="ver-pill-name">${escapeHtml(kv.name)}</span><span class="ver-pill-val mono" title="${escapeHtml(kv.version)}">${escapeHtml(kv.version)}</span></div>`)
      .join("");

    const thead = document.getElementById("upd-thead");
    const tbody = document.getElementById("upd-tbody");
    const q = updQuery.trim().toLowerCase();

    if (updTab === "upgradable") {
      thead.innerHTML = `<tr><th>Package</th><th>Installed Version</th><th>Available Update</th><th>Type</th><th>Repository</th><th>Action</th></tr>`;
      let list = (updData.upgradable || []).filter((u) => !q || u.name.toLowerCase().includes(q) || u.candidate.toLowerCase().includes(q));
      tbody.innerHTML = list.length
        ? list.map((u) => {
            const busy = updBusyPkgs.has(u.name) || updBusyPkgs.has("__all__");
            return `
            <tr>
              <td class="mono"><strong>${escapeHtml(u.name)}</strong></td>
              <td class="mono text-muted">${escapeHtml(u.current)}</td>
              <td class="mono text-blue">${escapeHtml(u.candidate)}</td>
              <td>${u.security ? `<span class="sec-badge sec-fail">SECURITY</span>` : `<span class="sec-badge sec-pass">UPDATE</span>`}</td>
              <td class="text-muted mono" style="font-size:11px">${escapeHtml(u.repo)}</td>
              <td>
                <button class="btn btn-xs btn-blue" data-upd-pkg="${escapeHtml(u.name)}" ${busy ? "disabled" : ""}>
                  ${updBusyPkgs.has(u.name) ? "Updating..." : "Update"}
                </button>
              </td>
            </tr>`;
          }).join("")
        : `<tr><td colspan="6" class="text-blue" style="text-align:center;padding:24px">All system packages are up to date!</td></tr>`;
    } else if (updTab === "installed") {
      thead.innerHTML = `<tr><th>Package</th><th>Installed Version</th><th>Architecture</th></tr>`;
      const list = updData.installed || [];
      tbody.innerHTML = list.length
        ? list.map((p) => `
            <tr>
              <td class="mono"><strong>${escapeHtml(p.name)}</strong></td>
              <td class="mono text-blue">${escapeHtml(p.version)}</td>
              <td class="mono text-muted">${escapeHtml(p.arch)}</td>
            </tr>`).join("")
        : `<tr><td colspan="3" class="text-muted" style="text-align:center;padding:22px">No packages matching "${escapeHtml(updQuery)}".</td></tr>`;
    } else if (updTab === "images") {
      thead.innerHTML = `<tr><th>Repository</th><th>Tag</th><th>Image ID</th><th>Size</th><th>Created</th></tr>`;
      const list = (updData.docker_images || []).filter((i) => !q || i.repo.toLowerCase().includes(q) || i.tag.toLowerCase().includes(q));
      tbody.innerHTML = list.length
        ? list.map((i) => `
            <tr>
              <td class="mono"><strong>${escapeHtml(i.repo)}</strong></td>
              <td><span class="chip chip-blue mono">${escapeHtml(i.tag)}</span></td>
              <td class="mono text-muted">${escapeHtml(i.id)}</td>
              <td class="mono">${formatBytes(i.size)}</td>
              <td class="mono text-muted">${escapeHtml(i.created_str)}</td>
            </tr>`).join("")
        : `<tr><td colspan="5" class="text-muted" style="text-align:center;padding:22px">No local Docker images found.</td></tr>`;
    } else {
      thead.innerHTML = `<tr><th>Timestamp</th><th>Action</th><th>Package</th><th>Version Transition</th></tr>`;
      const list = (h.recent_dpkg || []).filter((r) => !q || r.package.toLowerCase().includes(q));
      tbody.innerHTML = list.length
        ? list.map((r) => `
            <tr>
              <td class="mono text-muted">${escapeHtml(r.time)}</td>
              <td><span class="sec-badge ${r.action === "upgrade" ? "sec-pass" : "sec-warn"}">${escapeHtml(r.action)}</span></td>
              <td class="mono"><strong>${escapeHtml(r.package)}</strong></td>
              <td class="mono text-blue" style="font-size:11.5px">${escapeHtml(r.detail)}</td>
            </tr>`).join("")
        : `<tr><td colspan="4" class="text-muted" style="text-align:center;padding:22px">No recent dpkg activity found.</td></tr>`;
    }
  }

  async function fetchUpdates(force = false) {
    try {
      const qs = new URLSearchParams({ force: force ? "1" : "0", q: updQuery });
      updData = await api(`/api/updates?${qs.toString()}`);
      renderUpdates();
    } catch (err) {
      toast(`Updates error: ${err.message}`, "error");
    }
  }

  function showSudoersModal(pkg, upgradeAll) {
    const shellCmd = upgradeAll
      ? "sudo apt-get update && sudo apt-get upgrade -y"
      : `sudo apt-get install -y --only-upgrade -- ${pkg}`;
    openModal({
      title: "Enable 1-Click APT Updates",
      sub: "Sentinel runs as non-root user 'ob1'",
      bodyHtml: `
        <p style="margin-top:0">To allow 1-click package upgrades directly from the web UI without granting full root, run this once on your server:</p>
        <pre class="log-viewer mono" style="max-height:80px;margin-bottom:12px">sudo /opt/Sentinel/deploy/enable-apt-updates.sh</pre>
        <p class="card-sub" style="margin:0">Or run this upgrade right now in Sentinel's interactive Terminal (where you can enter your sudo password):</p>
        <pre class="log-viewer mono" style="max-height:70px;margin-top:6px">${escapeHtml(shellCmd)}</pre>`,
      footerHtml: `
        <button class="btn btn-ghost btn-sm" id="upd-modal-close">Close</button>
        <button class="btn btn-primary btn-sm" id="upd-modal-term">Run in Terminal Now</button>`,
    });
    document.getElementById("upd-modal-close").addEventListener("click", closeModal);
    document.getElementById("upd-modal-term").addEventListener("click", () => {
      closeModal();
      navigate("terminal", true);
      setTimeout(() => window.SentinelTerminal?.executeCommand(shellCmd), 250);
    });
  }

  async function runPackageUpgrade(pkg = null, upgradeAll = false) {
    const busyKey = upgradeAll ? "__all__" : pkg;
    if (updBusyPkgs.has(busyKey)) return;
    updBusyPkgs.add(busyKey);
    renderUpdates();
    toast(upgradeAll ? "Upgrading all pending packages..." : `Updating package "${pkg}"...`);

    try {
      const res = await fetch("/api/updates/upgrade", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(upgradeAll ? { all: true } : { package: pkg }),
      });
      const data = await res.json().catch(() => ({}));
      updBusyPkgs.delete(busyKey);

      if (data.needs_sudoers) {
        renderUpdates();
        showSudoersModal(pkg, upgradeAll);
        return;
      }
      if (!res.ok || !data.ok) {
        if (data.updates) updData = data.updates;
        renderUpdates();
        toast(`Failed to update ${upgradeAll ? "packages" : `"${pkg}"`}: ${data.error || "error"}`, "error");
        return;
      }
      if (data.updates) updData = data.updates;
      renderUpdates();
      toast(upgradeAll ? "All pending packages upgraded!" : `Package "${pkg}" updated!`);
    } catch (err) {
      updBusyPkgs.delete(busyKey);
      renderUpdates();
      toast(`Upgrade error: ${err.message}`, "error");
    }
  }

  /* ======================= 2. HARDWARE INVENTORY ======================= */
  let hwData = null;
  let hwDevCat = "all";

  function kvHtml(pairs) {
    return pairs
      .filter(([, v]) => v !== "" && v !== undefined && v !== null)
      .map(([k, v]) => `<div class="hw-kv"><span class="hw-k">${escapeHtml(k)}</span><span class="hw-v mono">${escapeHtml(v)}</span></div>`)
      .join("");
  }

  function renderHardwareDevices() {
    if (!hwData) return;
    const rows = [];
    if (hwDevCat === "all" || hwDevCat !== "USB") {
      (hwData.pci || []).forEach((p) => {
        if (hwDevCat !== "all" && p.category !== hwDevCat) return;
        rows.push(`
          <tr>
            <td><span class="chip ${p.category === "GPU" ? "chip-pink" : "chip-blue"}">${escapeHtml(p.category)}</span></td>
            <td class="mono text-muted">${escapeHtml(p.slot)}</td>
            <td class="text-muted">${escapeHtml(p.class)}</td>
            <td class="mono">${escapeHtml(p.device)}</td>
          </tr>`);
      });
    }
    if (hwDevCat === "all" || hwDevCat === "USB") {
      (hwData.usb || []).forEach((u) => {
        rows.push(`
          <tr>
            <td><span class="chip chip-neutral">USB</span></td>
            <td class="mono text-muted">Bus ${escapeHtml(u.bus)}:${escapeHtml(u.device)}</td>
            <td class="mono text-muted">${escapeHtml(u.id)}</td>
            <td class="mono">${escapeHtml(u.name)}</td>
          </tr>`);
      });
    }
    document.getElementById("hw-devices-body").innerHTML = rows.length
      ? rows.join("")
      : `<tr><td colspan="4" class="text-muted" style="text-align:center;padding:18px">No hardware devices in this category.</td></tr>`;
  }

  async function fetchHardware() {
    try {
      hwData = await api("/api/hardware");
      const c = hwData.cpu || {};
      const m = hwData.motherboard || {};
      const r = hwData.ram || {};

      document.getElementById("hw-cpu-model").textContent = c.model || "CPU";
      document.getElementById("hw-cpu-arch").textContent = c.arch || "--";
      document.getElementById("hw-cpu-specs").innerHTML = kvHtml([
        ["Vendor", c.vendor || "-"],
        ["Cores / Threads", `${c.physical_cores || c.cores}C / ${c.cores}T (${c.sockets || 1} socket)`],
        ["Frequency (Cur / Max)", `${c.mhz_cur ? Math.round(parseFloat(c.mhz_cur)) + " MHz" : "-"} / ${c.mhz_max ? Math.round(parseFloat(c.mhz_max)) + " MHz" : "-"}`],
        ["Virtualization", c.virtualization || "None"],
        ["L1 / L2 Cache", `${c.l1d || "-"} / ${c.l2 || "-"}`],
        ["L3 Cache", c.l3 || "-"],
      ]);
      document.getElementById("hw-cpu-flags").innerHTML = (c.flags || [])
        .map((f) => `<span class="c-tag c-tag-port">${escapeHtml(f.toUpperCase())}</span>`).join("");

      document.getElementById("hw-mobo-title").textContent = [m.sys_vendor, m.product_name].filter(Boolean).join(" · ") || "System Board";
      document.getElementById("hw-chassis-chip").textContent = m.chassis_label || "Host";
      document.getElementById("hw-mobo-specs").innerHTML = kvHtml([
        ["Board Vendor", m.board_vendor || m.sys_vendor || "-"],
        ["Board Model", m.board_name || "-"],
        ["Board Version", m.board_version || "-"],
        ["Product Family", m.product_family || m.product_name || "-"],
        ["BIOS Vendor", m.bios_vendor || "-"],
        ["BIOS Version & Date", [m.bios_version, m.bios_date].filter(Boolean).join(" · ") || "-"],
      ]);

      document.getElementById("hw-ram-total-chip").textContent = formatBytes(r.total);
      document.getElementById("hw-ram-specs").innerHTML = kvHtml([
        ["Total Physical RAM", formatBytes(r.total)],
        ["Available RAM", formatBytes(r.available)],
        ["Swap Space", formatBytes(r.swap_total)],
        ["Page Cache / Buffers", `${formatBytes(r.cached)} / ${formatBytes(r.buffers)}`],
      ]);
      const mods = r.modules || [];
      document.getElementById("hw-ram-modules").innerHTML = mods.length
        ? mods.map((d) => `<div class="ip-row mono"><span><strong>${escapeHtml(d.locator || "DIMM")}</strong> · ${escapeHtml(d.manufacturer || "")}</span><span class="text-blue">${escapeHtml(d.size)} ${escapeHtml(d.type || "")} ${escapeHtml(d.speed || "")}</span></div>`).join("")
        : `<div class="card-sub">Per-slot DIMM serial/speed requires root SMBIOS (<code class="mono">dmidecode</code>).</div>`;

      document.getElementById("hw-drives-list").innerHTML = (hwData.drives || []).length
        ? hwData.drives.map((d) => `
            <div class="disk-item">
              <div class="disk-top">
                <span class="disk-mount mono">${escapeHtml(d.model)} <span class="chip ${d.media.includes("SSD") ? "chip-blue" : "chip-pink"}">${escapeHtml(d.media)}</span></span>
                <span class="mono text-blue"><strong>${formatBytes(d.size)}</strong></span>
              </div>
              <div class="disk-meta mono">${escapeHtml(d.name)} · ${escapeHtml(d.transport)}${d.serial ? ` · S/N ${escapeHtml(d.serial)}` : ""}</div>
              ${d.partitions?.length ? `<div class="c-tags" style="margin-top:6px">${d.partitions.map((p) => `<span class="c-tag">${escapeHtml(p.name)} (${formatBytes(p.size)}${p.mountpoint ? ` → ${escapeHtml(p.mountpoint)}` : ""})</span>`).join("")}</div>` : ""}
            </div>`).join("")
        : `<div class="card-sub">No physical block disks exposed.</div>`;

      renderHardwareDevices();
    } catch (err) {
      toast(`Hardware inventory error: ${err.message}`, "error");
    }
  }

  /* ======================= 3. NETWORK MAP ======================= */
  let netData = null;

  function renderNetworkMap() {
    if (!netData) return;
    const s = netData.summary || {};
    const h = netData.host || {};
    document.getElementById("netmap-kpi-if").textContent = s.interfaces ?? 0;
    document.getElementById("netmap-kpi-nets").textContent = s.docker_networks ?? 0;
    document.getElementById("netmap-kpi-ct").textContent = s.mapped_containers ?? 0;
    document.getElementById("netmap-kpi-ports").textContent = s.published_ports ?? 0;
    document.getElementById("netmap-gw-chip").textContent = `GW ${h.gateway || "-"}`;

    window.SentinelNetMap?.setData(netData);

    document.getElementById("netmap-ifaces-body").innerHTML = (netData.interfaces || [])
      .map((i) => `
        <tr>
          <td class="mono"><strong>${escapeHtml(i.name)}</strong></td>
          <td><span class="chip ${i.kind === "vpn" ? "chip-pink" : i.kind === "physical" ? "chip-blue" : "chip-neutral"}">${escapeHtml(i.kind)}</span></td>
          <td class="mono ${i.state === "UP" ? "text-blue" : "text-muted"}">${escapeHtml(i.state)}</td>
          <td class="mono" style="font-size:11.5px">${(i.addresses || []).map((a) => `${escapeHtml(a.ip)}/${escapeHtml(a.prefix)}`).join("<br>") || "-"}</td>
          <td class="mono text-muted" style="font-size:11.5px">${escapeHtml(i.mac || "-")}</td>
        </tr>`).join("");

    document.getElementById("netmap-routes-body").innerHTML = (netData.routes || [])
      .map((r) => `
        <tr>
          <td class="mono"><strong>${escapeHtml(r.dst)}</strong></td>
          <td class="mono text-blue">${escapeHtml(r.gateway)}</td>
          <td class="mono">${escapeHtml(r.dev)}</td>
          <td class="mono text-muted">${escapeHtml(r.prefsrc || "-")}</td>
        </tr>`).join("");
  }

  async function fetchNetworkMap() {
    try {
      netData = await api("/api/network");
      renderNetworkMap();
    } catch (err) {
      toast(`Network map error: ${err.message}`, "error");
    }
  }

  /* ======================= 4. CONNECTION HISTORY ======================= */
  let connData = null;
  let connSrc = "all";
  let connSearch = "";

  function renderConnections() {
    if (!connData) return;
    const s = connData.summary || {};
    document.getElementById("conn-kpi-total").textContent = s.total_events ?? 0;
    document.getElementById("conn-kpi-ips").textContent = s.unique_ips ?? 0;
    document.getElementById("conn-kpi-tcp").textContent = s.live_tcp_connections ?? 0;
    document.getElementById("conn-kpi-sess").textContent = `${s.active_sentinel_sessions ?? 0} web sess`;
    document.getElementById("conn-kpi-fail").textContent = s.failed_events ?? 0;

    document.getElementById("conn-top-ips").innerHTML = (connData.top_ips || []).length
      ? connData.top_ips.map((x) => `<div class="ip-row mono"><span>${escapeHtml(x.ip)}</span><span class="chip chip-blue">${x.count} events</span></div>`).join("")
      : `<div class="card-sub">No IP activity recorded yet.</div>`;

    document.getElementById("conn-top-users").innerHTML = (connData.top_users || []).length
      ? connData.top_users.map((x) => `<div class="ip-row mono"><span><strong>${escapeHtml(x.user)}</strong></span><span class="chip chip-pink">${x.count} events</span></div>`).join("")
      : `<div class="card-sub">No user sessions recorded yet.</div>`;

    const thead = document.getElementById("conn-thead");
    const tbody = document.getElementById("conn-tbody");
    const q = connSearch.trim().toLowerCase();

    if (connSrc === "tcp") {
      thead.innerHTML = `<tr><th>Remote IP</th><th>Remote Port</th><th>Local Port</th><th>Process</th></tr>`;
      const list = (connData.live_tcp || []).filter((c) => !q || c.remote_ip.toLowerCase().includes(q) || c.process.toLowerCase().includes(q) || String(c.local_port).includes(q));
      tbody.innerHTML = list.length
        ? list.map((c) => `
            <tr>
              <td class="mono text-blue"><strong>${escapeHtml(c.remote_ip)}</strong></td>
              <td class="mono text-muted">${escapeHtml(c.remote_port)}</td>
              <td class="mono text-pink">${escapeHtml(c.local_port)}</td>
              <td class="mono">${escapeHtml(c.process)}</td>
            </tr>`).join("")
        : `<tr><td colspan="4" class="text-muted" style="text-align:center;padding:22px">No established TCP connections match.</td></tr>`;
      return;
    }

    thead.innerHTML = `<tr><th>Time</th><th>Source</th><th>Name / User</th><th>IP Address</th><th>Service</th><th>Duration</th><th>Status</th><th>Details</th></tr>`;
    const list = (connData.history || []).filter((r) => {
      if (connSrc === "failed" && r.status !== "failed") return false;
      if (connSrc !== "all" && connSrc !== "failed" && r.source !== connSrc) return false;
      if (!q) return true;
      return (
        (r.ip || "").toLowerCase().includes(q) ||
        (r.user || "").toLowerCase().includes(q) ||
        (r.service || "").toLowerCase().includes(q) ||
        (r.detail || "").toLowerCase().includes(q)
      );
    });

    tbody.innerHTML = list.length
      ? list.map((r) => `
          <tr>
            <td class="mono text-muted" style="white-space:nowrap">${escapeHtml(r.time)}</td>
            <td><span class="chip ${r.source === "sentinel" ? "chip-pink" : r.source === "ssh" ? "chip-blue" : "chip-neutral"}">${escapeHtml(r.source)}</span></td>
            <td class="mono"><strong>${escapeHtml(r.user)}</strong></td>
            <td class="mono text-blue">${escapeHtml(r.ip)}</td>
            <td class="mono text-muted">${escapeHtml(r.service)}</td>
            <td class="mono">${escapeHtml(r.duration)}</td>
            <td><span class="sec-badge ${r.status === "failed" ? "sec-fail" : "sec-pass"}">${escapeHtml(r.status)}</span></td>
            <td class="cmd-cell mono" title="${escapeHtml(r.detail)}">${escapeHtml(r.detail)}</td>
          </tr>`).join("")
      : `<tr><td colspan="8" class="text-muted" style="text-align:center;padding:22px">No connection events match this filter.</td></tr>`;
  }

  async function fetchConnections() {
    try {
      connData = await api("/api/connections");
      renderConnections();
    } catch (err) {
      toast(`Connections error: ${err.message}`, "error");
    }
  }

  /* ======================= 5. BACKUP MONITORING ======================= */
  let bkData = null;

  function renderBackups() {
    if (!bkData) return;
    const s = bkData.summary || {};
    document.getElementById("bk-kpi-ok").textContent = s.healthy ?? 0;
    document.getElementById("bk-kpi-stale").textContent = s.stale ?? 0;
    document.getElementById("bk-kpi-err").textContent = s.problem ?? 0;
    document.getElementById("bk-kpi-size").textContent = formatBytes(s.total_size || 0);
    document.getElementById("bk-kpi-jobs").textContent = `${s.total ?? 0} jobs`;

    const badge = document.getElementById("nav-backups-badge");
    if (badge) {
      const bad = (s.stale || 0) + (s.problem || 0);
      badge.textContent = bad > 0 ? `${bad} WARN` : `${s.healthy ?? 0}/${s.total ?? 0}`;
      badge.className = `nav-badge ${bad > 0 ? "badge-pink" : "badge-blue"}`;
    }

    const grid = document.getElementById("bk-jobs-grid");
    const jobs = bkData.jobs || [];
    grid.innerHTML = jobs.length
      ? jobs.map((j) => {
          const stClass = j.status === "healthy" ? "st-running" : j.status === "stale" ? "st-paused" : "st-exited";
          const cardClass = j.status === "healthy" ? "up-up" : "up-down";
          const ageTxt = j.age_hours !== null && j.age_hours !== undefined ? `${j.age_hours}h ago` : "none";
          return `
            <article class="card uptime-card ${cardClass}">
              <div class="c-head">
                <div class="c-title-wrap">
                  <div class="c-name">${escapeHtml(j.name)}</div>
                  <div class="c-image mono">${escapeHtml(j.type.toUpperCase())} · ${escapeHtml(j.target)}</div>
                </div>
                <span class="status-pill ${stClass}">${escapeHtml(j.status)}</span>
              </div>
              <div class="c-meta-grid">
                <div class="c-meta-box">
                  <span class="c-meta-label">Latest Backup</span>
                  <span class="c-meta-val mono">${escapeHtml(ageTxt)} <span class="text-muted">(max ${j.max_age_hours}h)</span></span>
                </div>
                <div class="c-meta-box">
                  <span class="c-meta-label">Archives / Total Size</span>
                  <span class="c-meta-val mono text-blue">${j.file_count} files · ${formatBytes(j.total_size)}</span>
                </div>
              </div>
              ${j.latest ? `<div class="c-tags"><span class="c-tag c-tag-port">${escapeHtml(j.latest.name)}</span><span class="c-tag">${formatBytes(j.latest.size)}</span><span class="c-tag">${escapeHtml(j.latest.time_str)}</span></div>` : ""}
              ${j.error ? `<div class="notice-bar mono" style="padding:6px 10px">${escapeHtml(j.error)}</div>` : ""}
              <div class="c-actions">
                <button class="btn btn-xs btn-ghost" data-bk-act="files" data-id="${escapeHtml(j.id)}">Archives (${j.file_count})</button>
                <button class="btn btn-xs btn-danger" data-bk-act="delete" data-id="${escapeHtml(j.id)}">Remove</button>
              </div>
            </article>`;
        }).join("")
      : `<div class="empty-state" style="grid-column:1/-1"><div class="empty-title">No backup jobs configured</div><p class="empty-sub">Click "+ Add Backup Job" to monitor local folders or rclone cloud remotes.</p></div>`;

    const scheds = bkData.schedules || [];
    document.getElementById("bk-schedules-body").innerHTML = scheds.length
      ? scheds.map((sc) => `
          <tr>
            <td><span class="chip chip-blue mono">${escapeHtml(sc.kind)}</span></td>
            <td class="mono"><strong>${escapeHtml(sc.name)}</strong></td>
            <td class="mono text-muted">${escapeHtml(sc.schedule)}</td>
          </tr>`).join("")
      : `<tr><td colspan="3" class="text-muted" style="text-align:center;padding:18px">No backup cron jobs detected.</td></tr>`;
  }

  function openAddBackupModal() {
    openModal({
      title: "Add Backup Monitoring Job",
      sub: "Monitor a local archive directory or an rclone cloud remote",
      bodyHtml: `
        <div style="display:flex;flex-direction:column;gap:12px">
          <div><label class="c-meta-label" style="margin-bottom:4px">Job Name</label><input id="bk-name" class="input" style="width:100%" placeholder="e.g. Gitea Nightly Backups" /></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div>
              <label class="c-meta-label" style="margin-bottom:4px">Source Type</label>
              <select id="bk-type" class="select" style="width:100%"><option value="local">Local Directory</option><option value="rclone">Rclone Remote</option></select>
            </div>
            <div><label class="c-meta-label" style="margin-bottom:4px">Max Age Alert (hours)</label><input id="bk-age" type="number" class="input mono" style="width:100%" value="36" min="1" /></div>
          </div>
          <div><label class="c-meta-label" style="margin-bottom:4px">Target Path or Rclone Remote</label><input id="bk-target" class="input mono" style="width:100%" placeholder="/var/backups or gdrive-crypt:" /></div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
            <div><label class="c-meta-label" style="margin-bottom:4px">Filename Filter (optional)</label><input id="bk-pattern" class="input mono" style="width:100%" placeholder="e.g. .tar.gz" /></div>
            <div><label class="c-meta-label" style="margin-bottom:4px">Rclone Config Path (optional)</label><input id="bk-rcfg" class="input mono" style="width:100%" placeholder="/home/ob1/.config/rclone/rclone.conf" /></div>
          </div>
        </div>`,
      footerHtml: `<button class="btn btn-ghost btn-sm" id="bk-cancel">Cancel</button><button class="btn btn-primary btn-sm" id="bk-save">Add &amp; Scan</button>`,
    });
    document.getElementById("bk-cancel").addEventListener("click", closeModal);
    document.getElementById("bk-save").addEventListener("click", async () => {
      try {
        const res = await api("/api/backups/jobs", {
          method: "POST",
          body: JSON.stringify({
            name: document.getElementById("bk-name").value.trim(),
            type: document.getElementById("bk-type").value,
            target: document.getElementById("bk-target").value.trim(),
            pattern: document.getElementById("bk-pattern").value.trim(),
            rclone_config: document.getElementById("bk-rcfg").value.trim(),
            max_age_hours: parseInt(document.getElementById("bk-age").value, 10) || 36,
          }),
        });
        bkData = res.backups;
        closeModal();
        renderBackups();
        toast(`Backup job "${res.job.name}" added`);
      } catch (err) {
        toast(err.message, "error");
      }
    });
  }

  async function fetchBackups(force = false) {
    try {
      bkData = await api(`/api/backups?force=${force ? "1" : "0"}`);
      renderBackups();
    } catch (err) {
      toast(`Backups error: ${err.message}`, "error");
    }
  }

  /* ======================= INIT ======================= */
  function init() {
    // Updates events
    document.getElementById("upd-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      updTab = btn.dataset.tab;
      document.querySelectorAll("#upd-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderUpdates();
    });
    let updDeb = null;
    document.getElementById("upd-search").addEventListener("input", (e) => {
      updQuery = e.target.value;
      clearTimeout(updDeb);
      updDeb = setTimeout(() => {
        if (updTab === "installed") fetchUpdates(false);
        else renderUpdates();
      }, 200);
    });
    document.getElementById("btn-upd-refresh").addEventListener("click", () => fetchUpdates(true));
    document.getElementById("btn-upd-upgrade-all").addEventListener("click", () => runPackageUpgrade(null, true));
    document.getElementById("upd-tbody").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-upd-pkg]");
      if (!btn) return;
      runPackageUpgrade(btn.dataset.updPkg, false);
    });
    document.getElementById("btn-upd-apt-term").addEventListener("click", () => {
      navigate("terminal", true);
      setTimeout(() => window.SentinelTerminal?.executeCommand("sudo apt-get update && sudo apt-get upgrade"), 250);
    });
    document.getElementById("btn-upd-docker-term").addEventListener("click", () => {
      navigate("terminal", true);
      setTimeout(() => window.SentinelTerminal?.executeCommand("sudo /usr/local/bin/update-docker.sh && tail -n 30 /var/log/docker-update.log"), 250);
    });

    // Hardware events
    document.getElementById("hw-dev-filter").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      hwDevCat = btn.dataset.cat;
      document.querySelectorAll("#hw-dev-filter .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderHardwareDevices();
    });

    // Network Map events
    document.getElementById("btn-netmap-refresh").addEventListener("click", fetchNetworkMap);

    // Connections events
    document.getElementById("conn-filter-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      connSrc = btn.dataset.src;
      document.querySelectorAll("#conn-filter-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderConnections();
    });
    document.getElementById("conn-search").addEventListener("input", (e) => {
      connSearch = e.target.value;
      renderConnections();
    });
    document.getElementById("btn-conn-refresh").addEventListener("click", fetchConnections);

    // Backups events
    document.getElementById("btn-bk-rescan").addEventListener("click", () => fetchBackups(true));
    document.getElementById("btn-bk-add").addEventListener("click", openAddBackupModal);
    document.getElementById("bk-jobs-grid").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-bk-act]");
      if (!btn || !bkData) return;
      const act = btn.dataset.bkAct;
      const job = (bkData.jobs || []).find((j) => j.id === btn.dataset.id);
      if (!job) return;
      if (act === "files") {
        const list = job.recent_files || [];
        openModal({
          title: `Backup Archives — ${job.name}`,
          sub: `${job.target} (${job.file_count} files · ${formatBytes(job.total_size)})`,
          bodyHtml: list.length
            ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Archive File</th><th>Size</th><th>Modified</th></tr></thead><tbody>${list.map((f) => `<tr><td class="mono">${escapeHtml(f.name)}</td><td class="mono text-blue">${formatBytes(f.size)}</td><td class="mono text-muted">${escapeHtml(f.time_str)}</td></tr>`).join("")}</tbody></table></div>`
            : `<div class="text-muted">No archive files found for this job.</div>`,
        });
      } else if (act === "delete") {
        try {
          const res = await api(`/api/backups/jobs/${encodeURIComponent(job.id)}`, { method: "DELETE" });
          bkData = res.backups;
          renderBackups();
          toast(`Removed backup job "${job.name}"`);
        } catch (err) {
          toast(err.message, "error");
        }
      }
    });

    // Load data when visiting each route (always force-fresh on updates)
    window.Sentinel.onRouteChange((route) => {
      if (route === "updates") fetchUpdates(true);
      else if (route === "hardware") fetchHardware();
      else if (route === "network") fetchNetworkMap();
      else if (route === "connections") fetchConnections();
      else if (route === "backups") fetchBackups(false);
    });
  }

  document.addEventListener("DOMContentLoaded", init);
})();
