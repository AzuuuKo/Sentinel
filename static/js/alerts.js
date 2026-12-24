/* SENTINEL Alert Center & Live Bell */
(function () {
  const { api, copyText, escapeHtml, formatDuration, isPaused, toast } = window.Sentinel;

  let alertsData = { summary: {}, active: [], history: [], rules: [], webhook_url: "" };
  let notifData = { config: {}, deliveries: [] };
  let activeNotifChannel = "ntfy";
  let knownActiveKeys = new Set();
  let firstPoll = true;
  let rulesDirty = false;
  let notifDirty = false;

  function fmtTs(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleString([], {
      month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }

  function renderBadges() {
    const s = alertsData.summary || {};
    const active = s.active ?? 0;
    const bellBtn = document.getElementById("btn-top-alerts");
    const topCount = document.getElementById("top-alerts-count");
    const navBadge = document.getElementById("nav-alerts-badge");

    if (topCount) topCount.textContent = String(active);
    if (bellBtn) bellBtn.classList.toggle("has-alerts", active > 0);
    if (navBadge) {
      navBadge.textContent = String(active);
      navBadge.classList.toggle("hidden", active === 0);
    }
  }

  function renderAlertsPage() {
    const s = alertsData.summary || {};
    document.getElementById("al-kpi-active").textContent = s.active ?? 0;
    document.getElementById("al-kpi-crit").textContent = s.critical ?? 0;
    document.getElementById("al-kpi-warn").textContent = s.warning ?? 0;
    document.getElementById("al-kpi-hist").textContent = s.history_count ?? 0;

    // Active alerts
    const activeWrap = document.getElementById("alerts-active-list");
    const active = alertsData.active || [];
    if (!active.length) {
      activeWrap.innerHTML = `<div class="alert-nominal">All Systems Nominal — No active threshold alerts</div>`;
    } else {
      activeWrap.innerHTML = active
        .map((a) => {
          const metaParts = [escapeHtml(a.message), `Started ${fmtTs(a.started_at)}`];
          if (a.notify_count > 0) {
            metaParts.push(`Notified ${a.notify_count}×`);
            if (a.next_notify_in_sec != null && !a.acknowledged) {
              metaParts.push(`Next reminder in ${formatDuration(a.next_notify_in_sec)}`);
            }
          } else if (a.next_notify_in_sec != null && !a.acknowledged) {
            metaParts.push(`Cooldown (${formatDuration(a.next_notify_in_sec)} left)`);
          }
          return `
          <div class="alert-item sev-${escapeHtml(a.severity)}">
            <div>
              <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
                <span class="status-pill ${a.severity === "critical" ? "st-exited" : "st-paused"}">${escapeHtml(a.severity)}</span>
                <strong>${escapeHtml(a.title)}</strong>
                <span class="chip chip-pink mono">${escapeHtml(a.value)}</span>
                ${a.acknowledged ? `<span class="chip chip-blue">ACK</span>` : ""}
              </div>
              <div class="card-sub">${metaParts.join(" · ")}</div>
            </div>
            <div>
              ${!a.acknowledged ? `<button class="btn btn-xs btn-blue" data-ack-key="${escapeHtml(a.key)}">Acknowledge</button>` : ""}
            </div>
          </div>`;
        })
        .join("");
    }

    // Rules table (avoid clobbering while user is editing inputs)
    if (!rulesDirty) {
      const evalSec = Number(alertsData.eval_interval_sec) || 5;
      const metricBased = new Set(["cpu", "memory", "disk", "thermal", "load_per_core"]);
      const tbody = document.getElementById("alerts-rules-body");
      tbody.innerHTML = (alertsData.rules || [])
        .map((r) => {
          const isToggleOnly = r.metric === "uptime" || r.metric === "docker" || r.metric === "backup";
          const sustain = Number.isFinite(Number(r.sustain)) ? Number(r.sustain) : 1;
          const cooldown = Number.isFinite(Number(r.cooldown_min)) ? Number(r.cooldown_min) : 10;
          const sustainHint = metricBased.has(r.metric)
            ? `<span class="text-muted mono" title="${sustain} consecutive readings × ${evalSec}s">×${evalSec}s</span>`
            : `<span class="text-muted mono" title="${sustain} consecutive checks">×chk</span>`;
          return `
            <tr data-rule-id="${escapeHtml(r.id)}">
              <td><input type="checkbox" class="rule-enabled" ${r.enabled ? "checked" : ""} /></td>
              <td><strong>${escapeHtml(r.name)}</strong></td>
              <td class="rule-cell-nowrap">${isToggleOnly ? `<span class="text-muted mono">auto</span>` : `<input type="number" step="any" class="input input-sm mono rule-num-input rule-warn" value="${r.warn}" /> <span class="text-muted mono">${escapeHtml(r.unit)}</span>`}</td>
              <td class="rule-cell-nowrap">${isToggleOnly ? `<span class="text-muted mono">auto</span>` : `<input type="number" step="any" class="input input-sm mono rule-num-input rule-crit" value="${r.crit}" /> <span class="text-muted mono">${escapeHtml(r.unit)}</span>`}</td>
              <td class="rule-cell-nowrap"><input type="number" min="1" max="60" class="input input-sm mono rule-num-input rule-sustain" value="${sustain}" /> ${sustainHint}</td>
              <td class="rule-cell-nowrap"><input type="number" min="0" max="1440" class="input input-sm mono rule-num-input rule-cooldown" value="${cooldown}" /> <span class="text-muted mono">min</span></td>
            </tr>`;
        })
        .join("");
    }

    // History table
    const hbody = document.getElementById("alerts-history-body");
    const history = alertsData.history || [];
    if (!history.length) {
      hbody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;padding:22px">No alert events recorded yet.</td></tr>`;
    } else {
      hbody.innerHTML = history
        .map((h) => {
          const pillCls = h.status === "resolved" ? "st-running" : (h.status === "reminder" ? "st-paused" : "st-exited");
          return `
          <tr>
            <td class="mono">${fmtTs(h.ts)}</td>
            <td><span class="status-pill ${pillCls}">${escapeHtml(h.status)}</span></td>
            <td><span class="chip ${h.severity === "critical" ? "chip-pink" : "chip-neutral"} mono">${escapeHtml(h.severity)}</span></td>
            <td><strong>${escapeHtml(h.title)}</strong></td>
            <td class="mono">${escapeHtml(h.value || "-")}</td>
            <td class="text-muted">${escapeHtml(h.message)}${h.duration_sec ? ` (${formatDuration(h.duration_sec)})` : ""}</td>
          </tr>`;
        })
        .join("");
    }
  }

  function renderNotifications() {
    const cfg = notifData.config || {};
    if (!notifDirty) {
      const n = cfg.ntfy || {};
      const t = cfg.telegram || {};
      const w = cfg.webhook || {};
      const ev = cfg.events || {};

      document.getElementById("nf-ntfy-enabled").checked = Boolean(n.enabled);
      document.getElementById("nf-ntfy-topic").value = n.topic || "";
      document.getElementById("nf-ntfy-server").value = n.server_url || "https://ntfy.sh";
      document.getElementById("nf-ntfy-token").value = n.token || "";

      document.getElementById("nf-tg-enabled").checked = Boolean(t.enabled);
      document.getElementById("nf-tg-token").value = t.bot_token || "";
      document.getElementById("nf-tg-chat").value = t.chat_id || "";

      document.getElementById("nf-wh-enabled").checked = Boolean(w.enabled);
      document.getElementById("nf-wh-url").value = w.url || "";

      document.getElementById("nf-ev-crit").checked = ev.critical !== false;
      document.getElementById("nf-ev-warn").checked = ev.warning !== false;
      document.getElementById("nf-ev-res").checked = ev.resolved !== false;
      document.getElementById("nf-ev-sec").checked = ev.security !== false;
    }

    const delWrap = document.getElementById("notif-deliveries-list");
    const list = notifData.deliveries || [];
    if (!list.length) {
      delWrap.innerHTML = `<div class="card-sub">No phone pushes sent yet. Enable a channel and click "Send Test to Phone".</div>`;
    } else {
      delWrap.innerHTML = list
        .slice(0, 10)
        .map((d) => `
          <div class="ip-row mono" style="font-size:11px;padding:5px 8px">
            <span><strong>[${escapeHtml(d.channel)}]</strong> ${escapeHtml(d.title)} <span class="text-muted">(${fmtTs(d.ts)})</span></span>
            <span class="sec-badge ${d.ok ? "sec-pass" : "sec-fail"}" title="${escapeHtml(d.detail)}">${d.ok ? "SENT" : "FAILED"}</span>
          </div>`)
        .join("");
    }
  }

  function readNotifForm() {
    return {
      ntfy: {
        enabled: document.getElementById("nf-ntfy-enabled").checked,
        server_url: document.getElementById("nf-ntfy-server").value.trim() || "https://ntfy.sh",
        topic: document.getElementById("nf-ntfy-topic").value.trim(),
        token: document.getElementById("nf-ntfy-token").value.trim(),
      },
      telegram: {
        enabled: document.getElementById("nf-tg-enabled").checked,
        bot_token: document.getElementById("nf-tg-token").value.trim(),
        chat_id: document.getElementById("nf-tg-chat").value.trim(),
      },
      webhook: {
        enabled: document.getElementById("nf-wh-enabled").checked,
        url: document.getElementById("nf-wh-url").value.trim(),
      },
      events: {
        critical: document.getElementById("nf-ev-crit").checked,
        warning: document.getElementById("nf-ev-warn").checked,
        resolved: document.getElementById("nf-ev-res").checked,
        security: document.getElementById("nf-ev-sec").checked,
      },
    };
  }

  async function loadNotifications() {
    try {
      notifData = await api("/api/notifications");
      renderNotifications();
    } catch {}
  }

  async function saveRulesOnly() {
    const rows = document.querySelectorAll("#alerts-rules-body tr[data-rule-id]");
    const rules = Array.from(rows).map((tr) => {
      const obj = {
        id: tr.dataset.ruleId,
        enabled: tr.querySelector(".rule-enabled").checked,
      };
      const w = tr.querySelector(".rule-warn");
      const c = tr.querySelector(".rule-crit");
      const s = tr.querySelector(".rule-sustain");
      const cd = tr.querySelector(".rule-cooldown");
      if (w) obj.warn = parseFloat(w.value);
      if (c) obj.crit = parseFloat(c.value);
      if (s) {
        const parsedS = parseInt(s.value, 10);
        obj.sustain = Number.isFinite(parsedS) ? Math.max(1, parsedS) : 1;
      }
      if (cd) {
        const parsedCd = parseInt(cd.value, 10);
        obj.cooldown_min = Number.isFinite(parsedCd) ? Math.max(0, parsedCd) : 10;
      }
      return obj;
    });
    try {
      const res = await api("/api/alerts/config", {
        method: "POST",
        body: JSON.stringify({ rules }),
      });
      alertsData = res.alerts;
      rulesDirty = false;
      renderBadges();
      renderAlertsPage();
      toast("Alert threshold rules saved");
    } catch (err) {
      toast(`Save failed: ${err.message}`, "error");
    }
  }

  async function saveNotifications() {
    try {
      const res = await api("/api/notifications/config", {
        method: "POST",
        body: JSON.stringify(readNotifForm()),
      });
      notifData = res.notifications;
      notifDirty = false;
      renderNotifications();
      toast("Phone notification settings saved");
    } catch (err) {
      toast(`Failed to save notifications: ${err.message}`, "error");
    }
  }

  async function pollAlerts() {
    try {
      const data = await api("/api/alerts");
      const nextKeys = new Set((data.active || []).map((a) => a.key));
      if (!firstPoll) {
        (data.active || []).forEach((a) => {
          if (!knownActiveKeys.has(a.key)) {
            toast(`ALERT [${a.severity.toUpperCase()}]: ${a.title} (${a.value})`, "error");
          }
        });
      }
      firstPoll = false;
      knownActiveKeys = nextKeys;
      alertsData = data;
      renderBadges();
      if (window.Sentinel.getRoute() === "alerts") renderAlertsPage();
    } catch {}
  }

  function init() {
    document.getElementById("alerts-rules-body").addEventListener("input", () => { rulesDirty = true; });
    document.getElementById("alerts-rules-body").addEventListener("change", () => { rulesDirty = true; });
    document.getElementById("btn-alerts-save").addEventListener("click", saveRulesOnly);

    // Notification channel tabs
    document.getElementById("notif-channel-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      activeNotifChannel = btn.dataset.ch;
      document.querySelectorAll("#notif-channel-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      ["ntfy", "telegram", "webhook"].forEach((ch) => {
        document.getElementById(`notif-panel-${ch}`).classList.toggle("hidden", ch !== activeNotifChannel);
      });
    });

    ["notif-panel-ntfy", "notif-panel-telegram", "notif-panel-webhook"].forEach((id) => {
      const el = document.getElementById(id);
      el.addEventListener("input", () => { notifDirty = true; });
      el.addEventListener("change", () => { notifDirty = true; });
    });

    document.getElementById("btn-ntfy-copy").addEventListener("click", () => {
      const topic = document.getElementById("nf-ntfy-topic").value.trim();
      if (topic) copyText(topic, `Copied ntfy topic "${topic}"`);
    });

    document.getElementById("btn-ntfy-regen").addEventListener("click", async () => {
      try {
        const res = await api("/api/notifications/generate-topic", { method: "POST" });
        notifData = res.notifications;
        notifDirty = false;
        renderNotifications();
        toast("Generated a new private ntfy topic");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.getElementById("btn-notif-save").addEventListener("click", saveNotifications);

    document.getElementById("btn-notif-test").addEventListener("click", async () => {
      const btn = document.getElementById("btn-notif-test");
      btn.disabled = true;
      btn.textContent = "Sending...";
      try {
        const res = await api("/api/notifications/test", {
          method: "POST",
          body: JSON.stringify({ channel: activeNotifChannel, config: readNotifForm() }),
        });
        if (res.notifications) {
          notifData = res.notifications;
          renderNotifications();
        }
        toast(`Test push sent via ${activeNotifChannel}! Check your phone.`);
      } catch (err) {
        toast(`Push test failed (${activeNotifChannel}): ${err.message}`, "error");
        loadNotifications();
      } finally {
        btn.disabled = false;
        btn.textContent = "Send Test to Phone";
      }
    });

    document.getElementById("alerts-active-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-ack-key]");
      if (!btn) return;
      try {
        const res = await api("/api/alerts/ack", { method: "POST", body: JSON.stringify({ key: btn.dataset.ackKey }) });
        alertsData = res.alerts;
        renderBadges();
        renderAlertsPage();
        toast("Alert acknowledged");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    document.getElementById("btn-alerts-clear").addEventListener("click", async () => {
      try {
        const res = await api("/api/alerts/clear-history", { method: "POST" });
        alertsData = res.alerts;
        renderAlertsPage();
        toast("Alert history cleared");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "alerts") {
        rulesDirty = false;
        notifDirty = false;
        renderAlertsPage();
        pollAlerts();
        loadNotifications();
      }
    });

    pollAlerts();
    setInterval(() => {
      if (!isPaused()) pollAlerts();
    }, 6000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
