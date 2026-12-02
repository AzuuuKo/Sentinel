/* SENTINEL Electricity Consumption & Cost Calculator + Evolution Charts */
(function () {
  const { api, escapeHtml, isPaused, toast } = window.Sentinel;

  let powerData = null;
  let chartMode = "live"; // "live" | "hourly" | "daily"
  let chartMetric = "watts"; // "watts" | "cost"
  let cfgDirty = false;

  function fmtMoney(amount, currency, dec = 2) {
    const val = Number(amount || 0).toFixed(dec);
    return currency === "$" || currency === "£" ? `${currency}${val}` : `${val} ${currency}`;
  }

  function drawPowerChart() {
    const canvas = document.getElementById("chart-power-evo");
    if (!canvas || !canvas.parentElement || !powerData) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(260, canvas.parentElement.clientWidth);
    const height = Math.max(200, canvas.parentElement.clientHeight);
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const padL = 56, padR = 16, padT = 16, padB = 26;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const cur = powerData.active_tariff?.currency || "€";

    if (chartMode === "live") {
      document.getElementById("pw-chart-title").textContent = "Live Power Evolution";
      document.getElementById("pw-chart-sub").textContent = "Real-time Wall Power (Watts, pink) & CPU Load (%, blue)";

      const pts = powerData.series?.live || [];
      if (pts.length < 2) {
        ctx.fillStyle = "#64719c";
        ctx.font = '12px "JetBrains Mono", monospace';
        ctx.fillText("Collecting live power samples...", padL, padT + plotH / 2);
        return;
      }

      const maxW = Math.max(60, Math.ceil((Math.max(...pts.map((p) => p.watts)) * 1.25) / 10) * 10);

      // Grid + Y axis
      ctx.font = '11px "JetBrains Mono", monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (let i = 0; i <= 4; i++) {
        const y = padT + plotH * (1 - i / 4);
        ctx.strokeStyle = "rgba(126, 148, 224, 0.12)";
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(width - padR, y);
        ctx.stroke();
        ctx.fillStyle = "#64719c";
        ctx.fillText(`${Math.round((maxW * i) / 4)}W`, padL - 8, y);
      }

      // CPU overlay (scaled 0-100%)
      const cpuPts = pts.map((p, i) => ({
        x: padL + (i / Math.max(1, pts.length - 1)) * plotW,
        y: padT + plotH * (1 - Math.min(100, p.cpu || 0) / 100),
      }));
      ctx.save();
      ctx.beginPath();
      cpuPts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.strokeStyle = "rgba(0, 212, 255, 0.55)";
      ctx.setLineDash([4, 4]);
      ctx.lineWidth = 1.6;
      ctx.stroke();
      ctx.restore();

      // Watts glowing area + line
      const wPts = pts.map((p, i) => ({
        x: padL + (i / Math.max(1, pts.length - 1)) * plotW,
        y: padT + plotH * (1 - Math.min(maxW, p.watts) / maxW),
      }));
      const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, "rgba(255, 46, 151, 0.34)");
      grad.addColorStop(1, "rgba(0, 212, 255, 0.02)");

      ctx.beginPath();
      ctx.moveTo(wPts[0].x, padT + plotH);
      wPts.forEach((p) => ctx.lineTo(p.x, p.y));
      ctx.lineTo(wPts[wPts.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.save();
      ctx.beginPath();
      wPts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
      ctx.strokeStyle = "#ff2e97";
      ctx.lineWidth = 2.4;
      ctx.shadowColor = "#ff2e97";
      ctx.shadowBlur = 12;
      ctx.stroke();
      ctx.restore();

      const last = wPts[wPts.length - 1];
      ctx.beginPath();
      ctx.arc(last.x, last.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = "#ff62b4";
      ctx.fill();

      ctx.fillStyle = "#64719c";
      ctx.textAlign = "left";
      ctx.fillText(pts[0].label || "", padL, height - 8);
      ctx.textAlign = "right";
      ctx.fillText(pts[pts.length - 1].label || "now", width - padR, height - 8);
      return;
    }

    // Hourly (48h) or Daily (30d) bar evolution chart (Watts OR real Cost)
    const isHourly = chartMode === "hourly";
    const isCost = chartMetric === "cost";
    const series = isHourly ? (powerData.series?.hourly || []) : (powerData.series?.daily || []);
    document.getElementById("pw-chart-title").textContent = isHourly
      ? `Hourly ${isCost ? "Real Cost" : "Power"} Evolution (48h)`
      : `Daily ${isCost ? "Real Cost" : "Power"} Evolution (30d)`;
    document.getElementById("pw-chart-sub").textContent = isCost
      ? `Actual accumulated electricity cost (${cur}) per ${isHourly ? "hour" : "day"} from real metered history`
      : `Average Watts per ${isHourly ? "hour" : "day"} · Persisted across restarts`;

    if (!series.length) {
      ctx.fillStyle = "#64719c";
      ctx.font = '12px "JetBrains Mono", monospace';
      ctx.fillText("Historical consumption buckets will populate as Sentinel runs.", padL, padT + plotH / 2);
      return;
    }

    const vals = series.map((s) => (isCost ? (s.cost || 0) : (s.avg_watts || 0)));
    const maxVal = isCost
      ? Math.max(0.01, Math.max(...vals) * 1.28)
      : Math.max(50, Math.ceil((Math.max(...vals) * 1.25) / 10) * 10);

    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let i = 0; i <= 4; i++) {
      const y = padT + plotH * (1 - i / 4);
      ctx.strokeStyle = "rgba(126, 148, 224, 0.12)";
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillStyle = "#64719c";
      const v = (maxVal * i) / 4;
      ctx.fillText(isCost ? fmtMoney(v, cur, maxVal < 0.2 ? 3 : 2) : `${Math.round(v)}W`, padL - 8, y);
    }

    const gap = Math.max(4, Math.min(12, plotW / (series.length * 4)));
    const barW = Math.max(8, Math.min(46, (plotW - gap * (series.length - 1)) / series.length));
    const totalBarSpan = series.length * barW + (series.length - 1) * gap;
    const startX = padL + Math.max(0, (plotW - totalBarSpan) / 2);

    series.forEach((item, idx) => {
      const x = startX + idx * (barW + gap);
      const val = isCost ? (item.cost || 0) : (item.avg_watts || 0);
      const h = Math.max(4, (val / maxVal) * plotH);
      const y = padT + plotH - h;

      const grad = ctx.createLinearGradient(x, y, x, padT + plotH);
      grad.addColorStop(0, isCost ? "#00d4ff" : "#ff2e97");
      grad.addColorStop(1, isCost ? "#ff2e97" : "#00d4ff");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(x, y, barW, h, [5, 5, 0, 0]) : ctx.rect(x, y, barW, h);
      ctx.fill();

      if (series.length <= 16) {
        ctx.fillStyle = "#eef2ff";
        ctx.textAlign = "center";
        ctx.font = '10px "JetBrains Mono", monospace';
        const topLbl = isCost ? fmtMoney(item.cost, cur, item.cost < 0.1 ? 3 : 2) : `${item.avg_watts}W`;
        ctx.fillText(topLbl, x + barW / 2, Math.max(padT + 6, y - 8));
      }

      if (series.length <= 12 || idx === 0 || idx === series.length - 1 || idx % Math.ceil(series.length / 8) === 0) {
        ctx.fillStyle = "#9aa7cf";
        ctx.textAlign = "center";
        ctx.font = '10px "JetBrains Mono", monospace';
        ctx.fillText(item.label, x + barW / 2, height - 8);
      }
    });

    const latest = series[series.length - 1];
    ctx.textAlign = "right";
    ctx.fillStyle = "#7dd3fc";
    ctx.font = '10.5px "JetBrains Mono", monospace';
    ctx.fillText(`Latest (${latest.label}): ${latest.kwh} kWh · ${fmtMoney(latest.cost, cur, 3)}`, width - padR, padT - 4);
  }

  function renderSimulator() {
    const watts = parseFloat(document.getElementById("sim-watts")?.value || "45");
    const hours = parseFloat(document.getElementById("sim-hours")?.value || "24");
    const cur = powerData?.active_tariff?.currency || "€";
    const price = powerData?.active_tariff?.blended_kwh ?? 0.2016;

    document.getElementById("sim-watts-val").textContent = `${watts} W`;
    document.getElementById("sim-hours-val").textContent = `${hours} h/day`;

    const calc = (days) => {
      const kwh = (watts / 1000) * hours * days;
      return { kwh: kwh.toFixed(days < 2 ? 2 : 1), cost: fmtMoney(kwh * price, cur) };
    };
    const d = calc(1), w = calc(7), m = calc(30.4375), y = calc(365.25);

    document.getElementById("sim-results-grid").innerHTML = [
      ["Per Day", `${d.cost}`, `${d.kwh} kWh`, "text-blue"],
      ["Per Week", `${w.cost}`, `${w.kwh} kWh`, ""],
      ["Per Month", `${m.cost}`, `${m.kwh} kWh`, "text-blue"],
      ["Per Year", `${y.cost}`, `${y.kwh} kWh`, "text-pink"],
    ]
      .map(
        ([k, cost, kwh, cls]) => `
        <div class="hw-kv">
          <span class="hw-k">${escapeHtml(k)}</span>
          <span class="hw-v mono ${cls}" style="font-size:15px">${escapeHtml(cost)}</span>
          <span class="card-sub mono" style="display:block">${escapeHtml(kwh)}</span>
        </div>`
      )
      .join("");
  }

  function renderPower() {
    if (!powerData) return;
    const cur = powerData.active_tariff?.currency || "€";
    const p = powerData.projections || {};

    const ht = powerData.history_totals || {};
    document.getElementById("nav-power-badge").textContent = `${Math.round(powerData.current_watts || 0)}W`;
    document.getElementById("pw-live-watts").textContent = Number(powerData.current_watts || 0).toFixed(1);
    document.getElementById("pw-live-sub").textContent =
      `History avg ${ht.avg_watts ?? powerData.avg_watts}W · Peak ${powerData.peak_watts}W · Recorded ${ht.span_label || "0s"} (${ht.kwh ?? 0} kWh / ${fmtMoney(ht.cost ?? 0, cur, 3)}) · ${powerData.source === "rapl" ? "Intel RAPL" : "Calibrated Model"}`;

    const tf = powerData.active_tariff || {};
    const modeTag = tf.is_offpeak ? " (HC)" : powerData.config?.dual_tariff ? " (HP)" : "";
    document.getElementById("pw-active-tariff").textContent = `${tf.price_kwh} ${cur}/kWh${modeTag}`;
    document.getElementById("pw-today-metered").textContent =
      `${Number(powerData.today_metered?.kwh || 0).toFixed(4)} kWh · ${fmtMoney(powerData.today_metered?.cost || 0, cur, 3)}`;
    document.getElementById("pw-co2-year").textContent = `${p.year?.co2_kg ?? 0} kg/yr`;

    ["day", "week", "month", "year"].forEach((k) => {
      const item = p[k] || {};
      document.getElementById(`pw-${k}-cost`).textContent = fmtMoney(item.cost, cur);
      document.getElementById(`pw-${k}-kwh`).textContent = `${item.kwh ?? 0} kWh`;
      document.getElementById(`pw-${k}-basis`).textContent = item.basis || "Measuring...";
      const covEl = document.getElementById(`pw-${k}-cov`);
      if (covEl) covEl.style.width = `${Math.max(2, Math.min(100, item.coverage_pct || 0))}%`;
    });

    if (!cfgDirty && powerData.config) {
      const c = powerData.config;
      document.getElementById("pw-cfg-currency").value = c.currency || "€";
      document.getElementById("pw-cfg-price").value = c.price_kwh ?? 0.2016;
      document.getElementById("pw-cfg-idle").value = c.idle_watts ?? 32;
      document.getElementById("pw-cfg-max").value = c.max_watts ?? 115;
      document.getElementById("pw-cfg-psu").value = c.psu_efficiency ?? 88;
      document.getElementById("pw-cfg-co2").value = c.co2_g_kwh ?? 50;
      document.getElementById("pw-cfg-dual").checked = Boolean(c.dual_tariff);
      document.getElementById("pw-cfg-offprice").value = c.offpeak_price_kwh ?? 0.1635;
      document.getElementById("pw-cfg-offstart").value = c.offpeak_start ?? 22;
      document.getElementById("pw-cfg-offend").value = c.offpeak_end ?? 6;
      document.getElementById("pw-dual-fields").classList.toggle("hidden", !c.dual_tariff);
    }

    drawPowerChart();
    renderSimulator();
  }

  async function savePowerConfig() {
    const payload = {
      currency: document.getElementById("pw-cfg-currency").value,
      price_kwh: parseFloat(document.getElementById("pw-cfg-price").value),
      idle_watts: parseFloat(document.getElementById("pw-cfg-idle").value),
      max_watts: parseFloat(document.getElementById("pw-cfg-max").value),
      psu_efficiency: parseFloat(document.getElementById("pw-cfg-psu").value),
      co2_g_kwh: parseFloat(document.getElementById("pw-cfg-co2").value),
      dual_tariff: document.getElementById("pw-cfg-dual").checked,
      offpeak_price_kwh: parseFloat(document.getElementById("pw-cfg-offprice").value),
      offpeak_start: parseInt(document.getElementById("pw-cfg-offstart").value, 10),
      offpeak_end: parseInt(document.getElementById("pw-cfg-offend").value, 10),
    };
    try {
      const res = await api("/api/power/config", { method: "POST", body: JSON.stringify(payload) });
      powerData = res.power;
      cfgDirty = false;
      renderPower();
      toast("Electricity tariff & power calibration saved");
    } catch (err) {
      toast(`Failed to save settings: ${err.message}`, "error");
    }
  }

  async function pollPower() {
    try {
      powerData = await api("/api/power");
      if (window.Sentinel.getRoute() === "power") {
        renderPower();
      } else {
        const badge = document.getElementById("nav-power-badge");
        if (badge) badge.textContent = `${Math.round(powerData.current_watts || 0)}W`;
      }
    } catch {}
  }

  function init() {
    document.getElementById("pw-chart-tabs")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      chartMode = btn.dataset.mode;
      document.querySelectorAll("#pw-chart-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      drawPowerChart();
    });

    document.getElementById("pw-metric-toggle")?.addEventListener("click", (e) => {
      const btn = e.target.closest(".seg-btn");
      if (!btn) return;
      chartMetric = btn.dataset.metric;
      document.querySelectorAll("#pw-metric-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (chartMode === "live" && chartMetric === "cost") {
        chartMode = "hourly";
        document.querySelectorAll("#pw-chart-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === "hourly"));
      }
      drawPowerChart();
    });

    ["pw-cfg-currency", "pw-cfg-price", "pw-cfg-idle", "pw-cfg-max", "pw-cfg-psu", "pw-cfg-co2", "pw-cfg-offprice", "pw-cfg-offstart", "pw-cfg-offend"].forEach((id) => {
      document.getElementById(id)?.addEventListener("input", () => { cfgDirty = true; });
    });

    document.getElementById("pw-cfg-dual")?.addEventListener("change", (e) => {
      cfgDirty = true;
      document.getElementById("pw-dual-fields").classList.toggle("hidden", !e.target.checked);
    });

    document.getElementById("btn-pw-save")?.addEventListener("click", savePowerConfig);

    document.getElementById("sim-watts")?.addEventListener("input", renderSimulator);
    document.getElementById("sim-hours")?.addEventListener("input", renderSimulator);
    document.getElementById("btn-pw-sync-sim")?.addEventListener("click", () => {
      if (!powerData) return;
      document.getElementById("sim-watts").value = Math.round(powerData.projected_watts || powerData.current_watts || 40);
      document.getElementById("sim-hours").value = 24;
      renderSimulator();
    });

    window.addEventListener("resize", () => {
      if (window.Sentinel.getRoute() === "power") drawPowerChart();
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "power") {
        cfgDirty = false;
        pollPower();
      }
    });

    pollPower();
    setInterval(() => {
      if (!isPaused()) pollPower();
    }, 3000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
