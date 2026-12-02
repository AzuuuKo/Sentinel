/* SENTINEL Core App, Router & Utilities */
window.Sentinel = (function () {
  const routes = {
    monitor: {
      path: "/",
      title: "System Monitor",
      subtitle: "Real-time Linux kernel & hardware telemetry",
    },
    terminal: {
      path: "/terminal",
      title: "Linux Terminal",
      subtitle: "Interactive PTY shell & diagnostic command runner",
    },
    docker: {
      path: "/docker",
      title: "Docker Fleet",
      subtitle: "Container lifecycle, runtime metrics, logs & inspection",
    },
    logs: {
      path: "/logs",
      title: "Logs Visualizer",
      subtitle: "Systemd journal, /var/log files & container log analytics",
    },
    uptime: {
      path: "/uptime",
      title: "Service Uptime",
      subtitle: "HTTP/HTTPS availability probes, latency tracking & outage history",
    },
    alerts: {
      path: "/alerts",
      title: "Alert Center",
      subtitle: "Real-time CPU, memory, disk, thermal, Docker & uptime alerting",
    },
    security: {
      path: "/security",
      title: "Security Watch",
      subtitle: "SSH intrusion telemetry, open ports, hardening & Sentinel auth audit",
    },
    updates: {
      path: "/updates",
      title: "Update Manager",
      subtitle: "Installed software versions, pending APT security patches & Docker images",
    },
    hardware: {
      path: "/hardware",
      title: "Hardware Inventory",
      subtitle: "CPU architecture, motherboard/BIOS, RAM, storage drives & PCI/USB devices",
    },
    network: {
      path: "/network",
      title: "Network Map",
      subtitle: "Host interfaces, routes, Docker networks, container IPs & exposed ports",
    },
    connections: {
      path: "/connections",
      title: "Connection History",
      subtitle: "SSH sessions, Sentinel logins, IP addresses, durations & live TCP peers",
    },
    backups: {
      path: "/backups",
      title: "Backup Monitor",
      subtitle: "Local & cloud rclone backup freshness, retention, storage size & schedules",
    },
    power: {
      path: "/power",
      title: "Power & Cost",
      subtitle: "Live electricity draw, Day / Week / Month / Year cost & evolution graph",
    },
  };

  let currentRoute = "monitor";
  let paused = false;
  const routeListeners = [];

  function formatBytes(bytes, decimals = 1) {
    if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
    const k = 1024;
    const units = ["B", "KB", "MB", "GB", "TB", "PB"];
    const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(k)));
    return `${(bytes / Math.pow(k, i)).toFixed(i === 0 ? 0 : decimals)} ${units[i]}`;
  }

  function formatRate(bps) {
    return `${formatBytes(bps, 1)}/s`;
  }

  function formatDuration(totalSeconds) {
    const s = Math.max(0, Math.floor(totalSeconds || 0));
    const days = Math.floor(s / 86400);
    const hrs = Math.floor((s % 86400) / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    if (days > 0) return `${days}d ${hrs}h ${mins}m`;
    if (hrs > 0) return `${hrs}h ${mins}m ${secs}s`;
    if (mins > 0) return `${mins}m ${secs}s`;
    return `${secs}s`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function toast(message, kind = "info") {
    const stack = document.getElementById("toast-stack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = `toast ${kind === "error" ? "toast-error" : ""}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transform = "translateY(8px)";
      el.style.transition = "all 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 3200);
  }

  async function api(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { raw: text };
    }
    if (res.status === 401) {
      window.location.replace(`/login?next=${encodeURIComponent(window.location.pathname)}`);
      throw new Error("Session expired");
    }
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  function copyText(text, label = "Copied to clipboard") {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => toast(label),
        () => fallbackCopy(text, label)
      );
    } else {
      fallbackCopy(text, label);
    }
  }

  function fallbackCopy(text, label) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      toast(label);
    } catch {
      toast("Unable to copy", "error");
    }
    ta.remove();
  }

  // Modal helpers
  function openModal({ title, sub = "", bodyHtml = "", headerActionsHtml = "", footerHtml = "" }) {
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-sub").textContent = sub;
    document.getElementById("modal-body").innerHTML = bodyHtml;
    document.getElementById("modal-header-actions").innerHTML = headerActionsHtml;
    const footer = document.getElementById("modal-footer");
    if (footerHtml) {
      footer.innerHTML = footerHtml;
      footer.classList.remove("hidden");
    } else {
      footer.innerHTML = "";
      footer.classList.add("hidden");
    }
    document.getElementById("modal-backdrop").classList.remove("hidden");
  }

  function closeModal() {
    document.getElementById("modal-backdrop").classList.add("hidden");
    document.dispatchEvent(new CustomEvent("sentinel:modal-closed"));
  }

  function routeFromPath(pathname) {
    if (pathname.startsWith("/terminal")) return "terminal";
    if (pathname.startsWith("/docker")) return "docker";
    if (pathname.startsWith("/logs")) return "logs";
    if (pathname.startsWith("/uptime")) return "uptime";
    if (pathname.startsWith("/alerts")) return "alerts";
    if (pathname.startsWith("/security")) return "security";
    if (pathname.startsWith("/updates")) return "updates";
    if (pathname.startsWith("/hardware")) return "hardware";
    if (pathname.startsWith("/network")) return "network";
    if (pathname.startsWith("/connections")) return "connections";
    if (pathname.startsWith("/backups")) return "backups";
    if (pathname.startsWith("/power")) return "power";
    return "monitor";
  }

  function navigate(routeName, push = true, opts = {}) {
    if (!routes[routeName]) routeName = "monitor";
    currentRoute = routeName;
    const meta = routes[routeName];

    if (push && window.location.pathname !== meta.path) {
      window.history.pushState({ route: routeName }, "", meta.path);
    }

    document.getElementById("page-title").textContent = meta.title;
    document.getElementById("page-subtitle").textContent = meta.subtitle;

    document.querySelectorAll(".nav-item, .mb-item[data-route]").forEach((el) => {
      el.classList.toggle("active", el.dataset.route === routeName);
    });
    document.querySelectorAll(".page").forEach((el) => {
      el.classList.toggle("active", el.id === `page-${routeName}`);
    });
    closeSidebar();

    routeListeners.forEach((fn) => fn(routeName, opts));
  }

  function openSidebar() {
    document.getElementById("sidebar")?.classList.add("open");
    document.getElementById("sidebar-backdrop")?.classList.remove("hidden");
    document.body.classList.add("drawer-open");
  }

  function closeSidebar() {
    document.getElementById("sidebar")?.classList.remove("open");
    document.getElementById("sidebar-backdrop")?.classList.add("hidden");
    document.body.classList.remove("drawer-open");
  }

  function onRouteChange(fn) {
    routeListeners.push(fn);
  }

  function isPaused() {
    return paused;
  }

  function getRoute() {
    return currentRoute;
  }

  function init() {
    // Nav clicks (sidebar + mobile bottom bar)
    document.querySelectorAll(".nav-item, .mb-item[data-route]").forEach((link) => {
      link.addEventListener("click", (e) => {
        e.preventDefault();
        navigate(link.dataset.route, true);
      });
    });

    // Mobile drawer controls
    document.getElementById("btn-mobile-menu")?.addEventListener("click", openSidebar);
    document.getElementById("btn-mobile-more")?.addEventListener("click", openSidebar);
    document.getElementById("btn-sidebar-close")?.addEventListener("click", closeSidebar);
    document.getElementById("sidebar-backdrop")?.addEventListener("click", closeSidebar);

    window.addEventListener("popstate", () => {
      navigate(routeFromPath(window.location.pathname), false);
    });

    // Pause toggle
    const pauseBtn = document.getElementById("btn-pause-telemetry");
    pauseBtn.addEventListener("click", () => {
      paused = !paused;
      document.getElementById("pause-label").textContent = paused ? "Paused" : "Live";
      pauseBtn.querySelector(".btn-dot").classList.toggle("paused", paused);
      document.getElementById("live-pulse-dot").classList.toggle("paused", paused);
      toast(paused ? "Live telemetry paused" : "Live telemetry resumed");
    });

    // Modal close events
    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("modal-backdrop").addEventListener("click", (e) => {
      if (e.target.id === "modal-backdrop") closeModal();
    });
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeSidebar();
        if (!document.getElementById("modal-backdrop").classList.contains("hidden")) {
          closeModal();
        }
      }
    });

    // Live clock
    const updateClock = () => {
      const now = new Date();
      document.getElementById("top-clock").textContent = now.toTimeString().slice(0, 8);
    };
    updateClock();
    setInterval(updateClock, 1000);

    // Topbar alert bell shortcut
    const bellBtn = document.getElementById("btn-top-alerts");
    if (bellBtn) {
      bellBtn.addEventListener("click", () => navigate("alerts", true));
    }

    // Logout & user badge
    const logoutBtn = document.getElementById("btn-logout");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await fetch("/api/auth/logout", { method: "POST" });
        } finally {
          window.location.replace("/login");
        }
      });
      fetch("/api/auth/status")
        .then((r) => r.json())
        .then((d) => {
          const lbl = document.getElementById("auth-user-label");
          if (lbl && d.username) lbl.textContent = `${d.username} ·`;
        })
        .catch(() => {});
    }

    // Initial route
    navigate(routeFromPath(window.location.pathname), false);
  }

  document.addEventListener("DOMContentLoaded", init);

  return {
    api,
    copyText,
    escapeHtml,
    formatBytes,
    formatDuration,
    formatRate,
    getRoute,
    isPaused,
    navigate,
    onRouteChange,
    openModal,
    closeModal,
    toast,
  };
})();
