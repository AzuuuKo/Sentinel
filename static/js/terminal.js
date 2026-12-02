/* SENTINEL Interactive Linux Terminal (WebSocket PTY + Built-in ANSI/VT100 Screen) */
window.SentinelTerminal = (function () {
  const { api, copyText, escapeHtml, toast } = window.Sentinel;

  const ANSI_16 = [
    "#181d38", "#ff476f", "#00e5a8", "#fbbf24",
    "#3898ff", "#ff2e97", "#00d4ff", "#dce4ff",
    "#55618a", "#ff6b93", "#4dffca", "#fde047",
    "#60a5fa", "#ff6ec7", "#5ce8ff", "#ffffff",
  ];

  function xterm256Color(n) {
    if (n < 16) return ANSI_16[n] || "#eef2ff";
    if (n >= 232) {
      const v = 8 + (n - 232) * 10;
      return `rgb(${v},${v},${v})`;
    }
    const idx = n - 16;
    const r = Math.floor(idx / 36);
    const g = Math.floor((idx % 36) / 6);
    const b = idx % 6;
    const steps = [0, 95, 135, 175, 215, 255];
    return `rgb(${steps[r]},${steps[g]},${steps[b]})`;
  }

  class AnsiScreen {
    constructor(maxScrollback = 800) {
      this.maxScrollback = maxScrollback;
      this.reset();
    }

    reset() {
      this.lines = [[]];
      this.row = 0;
      this.col = 0;
      this.attr = { fg: null, bg: null, bold: false, dim: false, italic: false, underline: false, inverse: false };
      this.state = "normal";
      this.csiBuf = "";
      this.oscBuf = "";
    }

    _cloneAttr() {
      return { ...this.attr };
    }

    _ensureRow(r) {
      while (this.lines.length <= r) this.lines.push([]);
      if (this.lines.length > this.maxScrollback) {
        const drop = this.lines.length - this.maxScrollback;
        this.lines.splice(0, drop);
        this.row = Math.max(0, this.row - drop);
      }
    }

    _putChar(ch) {
      this._ensureRow(this.row);
      const line = this.lines[this.row];
      while (line.length < this.col) {
        line.push({ ch: " ", attr: {} });
      }
      line[this.col] = { ch, attr: this._cloneAttr() };
      this.col += 1;
    }

    write(text) {
      for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        const code = ch.charCodeAt(0);

        if (this.state === "esc") {
          if (ch === "[") {
            this.state = "csi";
            this.csiBuf = "";
          } else if (ch === "]") {
            this.state = "osc";
            this.oscBuf = "";
          } else if (ch === "(" || ch === ")") {
            this.state = "charset";
          } else {
            this.state = "normal";
          }
          continue;
        }

        if (this.state === "charset") {
          this.state = "normal";
          continue;
        }

        if (this.state === "osc") {
          if (code === 7) {
            this.state = "normal";
          } else if (ch === "\\" && this.oscBuf.endsWith("\x1b")) {
            this.state = "normal";
          } else {
            this.oscBuf += ch;
          }
          continue;
        }

        if (this.state === "csi") {
          if (code >= 0x40 && code <= 0x7e) {
            this._handleCsi(this.csiBuf, ch);
            this.state = "normal";
          } else {
            this.csiBuf += ch;
          }
          continue;
        }

        // Normal text state
        if (code === 27) {
          this.state = "esc";
        } else if (ch === "\r") {
          this.col = 0;
        } else if (ch === "\n") {
          this.row += 1;
          this._ensureRow(this.row);
        } else if (ch === "\b") {
          this.col = Math.max(0, this.col - 1);
        } else if (ch === "\t") {
          const next = (Math.floor(this.col / 8) + 1) * 8;
          while (this.col < next) this._putChar(" ");
        } else if (code === 7) {
          // bell - ignore
        } else if (code >= 32) {
          this._putChar(ch);
        }
      }
    }

    _handleCsi(rawParams, cmd) {
      const cleaned = rawParams.replace(/^[?>=]/, "");
      const params = cleaned ? cleaned.split(";").map((x) => parseInt(x, 10) || 0) : [];

      if (cmd === "m") {
        this._applySgr(params.length ? params : [0]);
      } else if (cmd === "K") {
        this._ensureRow(this.row);
        const mode = params[0] || 0;
        const line = this.lines[this.row];
        if (mode === 0) {
          line.splice(this.col);
        } else if (mode === 1) {
          for (let i = 0; i <= this.col && i < line.length; i++) line[i] = { ch: " ", attr: {} };
        } else if (mode === 2) {
          this.lines[this.row] = [];
        }
      } else if (cmd === "J") {
        const mode = params[0] || 0;
        if (mode === 2 || mode === 3) {
          this.lines = [[]];
          this.row = 0;
          this.col = 0;
        } else if (mode === 0) {
          this._ensureRow(this.row);
          this.lines[this.row].splice(this.col);
          this.lines.splice(this.row + 1);
        }
      } else if (cmd === "H" || cmd === "f") {
        const r = Math.max(0, (params[0] || 1) - 1);
        const c = Math.max(0, (params[1] || 1) - 1);
        this.row = r;
        this.col = c;
        this._ensureRow(this.row);
      } else if (cmd === "A") {
        this.row = Math.max(0, this.row - (params[0] || 1));
      } else if (cmd === "B") {
        this.row += params[0] || 1;
        this._ensureRow(this.row);
      } else if (cmd === "C") {
        this.col += params[0] || 1;
      } else if (cmd === "D") {
        this.col = Math.max(0, this.col - (params[0] || 1));
      } else if (cmd === "G") {
        this.col = Math.max(0, (params[0] || 1) - 1);
      } else if (cmd === "P") {
        this._ensureRow(this.row);
        this.lines[this.row].splice(this.col, params[0] || 1);
      } else if (cmd === "X") {
        this._ensureRow(this.row);
        const n = params[0] || 1;
        const line = this.lines[this.row];
        for (let i = 0; i < n; i++) {
          if (this.col + i < line.length) line[this.col + i] = { ch: " ", attr: {} };
        }
      }
    }

    _applySgr(codes) {
      for (let i = 0; i < codes.length; i++) {
        const c = codes[i];
        if (c === 0) {
          this.attr = { fg: null, bg: null, bold: false, dim: false, italic: false, underline: false, inverse: false };
        } else if (c === 1) this.attr.bold = true;
        else if (c === 2) this.attr.dim = true;
        else if (c === 3) this.attr.italic = true;
        else if (c === 4) this.attr.underline = true;
        else if (c === 7) this.attr.inverse = true;
        else if (c === 22) { this.attr.bold = false; this.attr.dim = false; }
        else if (c === 23) this.attr.italic = false;
        else if (c === 24) this.attr.underline = false;
        else if (c === 27) this.attr.inverse = false;
        else if (c >= 30 && c <= 37) this.attr.fg = ANSI_16[c - 30];
        else if (c === 39) this.attr.fg = null;
        else if (c >= 40 && c <= 47) this.attr.bg = ANSI_16[c - 40];
        else if (c === 49) this.attr.bg = null;
        else if (c >= 90 && c <= 97) this.attr.fg = ANSI_16[c - 90 + 8];
        else if (c >= 100 && c <= 107) this.attr.bg = ANSI_16[c - 100 + 8];
        else if (c === 38 || c === 48) {
          const isFg = c === 38;
          const mode = codes[i + 1];
          if (mode === 5 && codes[i + 2] !== undefined) {
            const col = xterm256Color(codes[i + 2]);
            if (isFg) this.attr.fg = col;
            else this.attr.bg = col;
            i += 2;
          } else if (mode === 2 && codes[i + 4] !== undefined) {
            const col = `rgb(${codes[i + 2]},${codes[i + 3]},${codes[i + 4]})`;
            if (isFg) this.attr.fg = col;
            else this.attr.bg = col;
            i += 4;
          }
        }
      }
    }

    toHtml(showCursor = true) {
      const htmlLines = [];
      for (let r = 0; r < this.lines.length; r++) {
        const line = this.lines[r];
        const isCursorRow = showCursor && r === this.row;
        const maxLen = isCursorRow ? Math.max(line.length, this.col + 1) : line.length;

        let out = "";
        let openStyle = "";

        for (let c = 0; c < maxLen; c++) {
          const cell = line[c] || { ch: " ", attr: {} };
          const isCur = isCursorRow && c === this.col;
          const chHtml = escapeHtml(cell.ch);

          if (isCur) {
            if (openStyle) { out += "</span>"; openStyle = ""; }
            out += `<span class="term-cursor">${chHtml}</span>`;
            continue;
          }

          const style = this._styleStr(cell.attr);
          if (style !== openStyle) {
            if (openStyle) out += "</span>";
            if (style) out += `<span style="${style}">`;
            openStyle = style;
          }
          out += chHtml;
        }
        if (openStyle) out += "</span>";
        htmlLines.push(`<div class="term-line">${out || " "}</div>`);
      }
      return htmlLines.join("");
    }

    toPlainText() {
      return this.lines.map((line) => line.map((c) => c.ch).join("")).join("\n");
    }

    _styleStr(a) {
      if (!a) return "";
      const parts = [];
      let fg = a.fg;
      let bg = a.bg;
      if (a.inverse) {
        const tmp = fg || "#e6ecff";
        fg = bg || "#05060f";
        bg = tmp;
      }
      if (fg) parts.push(`color:${fg}`);
      if (bg) parts.push(`background:${bg}`);
      if (a.bold) parts.push("font-weight:700");
      if (a.dim) parts.push("opacity:0.62");
      if (a.italic) parts.push("font-style:italic");
      if (a.underline) parts.push("text-decoration:underline");
      return parts.join(";");
    }
  }

  const screen = new AnsiScreen(900);
  let ws = null;
  let connected = false;
  let fontSize = 13.5;
  let currentContainer = null;
  let renderScheduled = false;
  let cmdHistory = [];
  let cmdHistIdx = -1;

  function calcDimensions() {
    const vp = document.getElementById("terminal-viewport");
    if (!vp) return { cols: 100, rows: 30 };
    const charW = fontSize * 0.62;
    const lineH = fontSize * 1.44;
    const cols = Math.max(40, Math.min(220, Math.floor((vp.clientWidth - 36) / charW)));
    const rows = Math.max(12, Math.min(80, Math.floor((vp.clientHeight - 30) / lineH)));
    return { cols, rows };
  }

  function scheduleRender() {
    if (renderScheduled) return;
    renderScheduled = true;
    requestAnimationFrame(() => {
      renderScheduled = false;
      const el = document.getElementById("terminal-screen");
      const vp = document.getElementById("terminal-viewport");
      if (!el || !vp) return;
      el.innerHTML = screen.toHtml(connected);
      vp.scrollTop = vp.scrollHeight;
    });
  }

  function setStatus(isLive, label) {
    connected = isLive;
    const pill = document.getElementById("term-status-pill");
    const meta = document.getElementById("term-meta-label");
    const navDot = document.getElementById("nav-term-dot");
    if (pill) {
      pill.textContent = isLive ? "PTY LIVE" : "DISCONNECTED";
      pill.classList.toggle("live", isLive);
    }
    if (meta && label) meta.textContent = label;
    if (navDot) navDot.classList.toggle("connected", isLive);
    scheduleRender();
  }

  function connect(containerId = null) {
    if (ws) {
      try { ws.close(); } catch {}
      ws = null;
    }
    currentContainer = containerId || null;
    screen.reset();
    const { cols, rows } = calcDimensions();
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const params = new URLSearchParams({ cols: String(cols), rows: String(rows) });
    if (currentContainer) params.set("container", currentContainer);

    setStatus(false, currentContainer ? `Attaching to container ${currentContainer}...` : "Connecting PTY...");
    const socket = new WebSocket(`${proto}//${window.location.host}/ws/terminal?${params.toString()}`);
    ws = socket;

    socket.addEventListener("open", () => {
      setStatus(true, currentContainer ? `docker exec ${currentContainer} (${cols}x${rows})` : `Interactive PTY (${cols}x${rows})`);
    });

    socket.addEventListener("message", (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "output") {
          screen.write(msg.data);
          scheduleRender();
        } else if (msg.type === "meta") {
          const target = msg.container ? `container:${msg.container}` : msg.shell;
          setStatus(true, `${target} · PID ${msg.pid} · ${msg.cols}×${msg.rows}`);
        } else if (msg.type === "exit") {
          screen.write(`\r\n\x1b[35m[Process exited with code ${msg.code}]\x1b[0m\r\n`);
          setStatus(false, `Session ended (exit ${msg.code})`);
        } else if (msg.type === "error") {
          screen.write(`\r\n\x1b[31m[Error] ${msg.message}\x1b[0m\r\n`);
          setStatus(false, "PTY error — use command bar below");
        }
      } catch {}
    });

    socket.addEventListener("close", () => {
      if (ws === socket) {
        setStatus(false, "Disconnected — click 'New Session' to reconnect");
      }
    });

    socket.addEventListener("error", () => {
      setStatus(false, "WebSocket error — command bar HTTP fallback active");
    });
  }

  function sendInput(data) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "input", data }));
      return true;
    }
    return false;
  }

  function sendResize() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const { cols, rows } = calcDimensions();
    ws.send(JSON.stringify({ type: "resize", cols, rows }));
  }

  async function executeCommand(cmd) {
    const trimmed = cmd.trim();
    if (!trimmed) return;
    cmdHistory.unshift(trimmed);
    if (cmdHistory.length > 50) cmdHistory.pop();
    cmdHistIdx = -1;

    if (sendInput(trimmed + "\r")) {
      return;
    }

    // Fallback: HTTP one-shot command execution
    screen.write(`\r\n\x1b[95m$\x1b[0m \x1b[96m${trimmed}\x1b[0m\r\n`);
    scheduleRender();
    try {
      const res = await api("/api/terminal/exec", {
        method: "POST",
        body: JSON.stringify({ command: trimmed }),
      });
      if (res.stdout) screen.write(res.stdout.replace(/\n/g, "\r\n"));
      if (res.stderr) screen.write(`\x1b[31m${res.stderr.replace(/\n/g, "\r\n")}\x1b[0m`);
      if (res.exit_code !== 0) {
        screen.write(`\x1b[35m[exit ${res.exit_code}]\x1b[0m\r\n`);
      }
      scheduleRender();
    } catch (err) {
      screen.write(`\x1b[31mError: ${err.message}\x1b[0m\r\n`);
      scheduleRender();
    }
  }

  function handleKeyDown(e) {
    // Allow browser clipboard copy when user has text selected
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c" && window.getSelection().toString()) {
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "v") {
      return; // handled by paste event
    }

    if (!connected) return;

    let seq = null;
    if (e.ctrlKey && !e.altKey && e.key.length === 1) {
      const upper = e.key.toUpperCase().charCodeAt(0);
      if (upper >= 65 && upper <= 90) {
        seq = String.fromCharCode(upper - 64);
      }
    } else if (e.key === "Enter") seq = "\r";
    else if (e.key === "Backspace") seq = "\x7f";
    else if (e.key === "Tab") seq = "\t";
    else if (e.key === "Escape") seq = "\x1b";
    else if (e.key === "ArrowUp") seq = "\x1b[A";
    else if (e.key === "ArrowDown") seq = "\x1b[B";
    else if (e.key === "ArrowRight") seq = "\x1b[C";
    else if (e.key === "ArrowLeft") seq = "\x1b[D";
    else if (e.key === "Home") seq = "\x1b[H";
    else if (e.key === "End") seq = "\x1b[F";
    else if (e.key === "Delete") seq = "\x1b[3~";
    else if (e.key === "PageUp") seq = "\x1b[5~";
    else if (e.key === "PageDown") seq = "\x1b[6~";
    else if (!e.ctrlKey && !e.metaKey && e.key.length === 1) {
      seq = e.key;
    }

    if (seq !== null) {
      e.preventDefault();
      sendInput(seq);
    }
  }

  function applyFontSize() {
    const el = document.getElementById("terminal-screen");
    if (el) el.style.fontSize = `${fontSize}px`;
    sendResize();
  }

  function openContainerShell(containerId, containerName) {
    window.Sentinel.navigate("terminal", true);
    toast(`Opening shell in ${containerName || containerId}...`);
    connect(containerId);
    setTimeout(() => document.getElementById("terminal-viewport")?.focus(), 120);
  }

  function init() {
    const vp = document.getElementById("terminal-viewport");
    vp.addEventListener("keydown", handleKeyDown);
    vp.addEventListener("paste", (e) => {
      if (!connected) return;
      const text = (e.clipboardData || window.clipboardData)?.getData("text");
      if (text) {
        e.preventDefault();
        sendInput(text);
      }
    });

    // Command bar form
    const form = document.getElementById("terminal-cmdbar");
    const input = document.getElementById("terminal-cmd-input");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = input.value;
      input.value = "";
      executeCommand(val);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowUp" && cmdHistory.length) {
        e.preventDefault();
        cmdHistIdx = Math.min(cmdHistory.length - 1, cmdHistIdx + 1);
        input.value = cmdHistory[cmdHistIdx] || "";
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        cmdHistIdx = Math.max(-1, cmdHistIdx - 1);
        input.value = cmdHistIdx >= 0 ? cmdHistory[cmdHistIdx] : "";
      }
    });

    // Quick command chips
    document.getElementById("quick-cmd-chips").addEventListener("click", (e) => {
      const chip = e.target.closest(".cmd-chip");
      if (!chip) return;
      executeCommand(chip.dataset.cmd);
      vp.focus();
    });

    // Toolbar buttons
    document.getElementById("btn-term-sigint").addEventListener("click", () => {
      sendInput("\x03");
      vp.focus();
    });
    document.getElementById("btn-term-clear").addEventListener("click", () => {
      screen.reset();
      if (connected) sendInput("\x0c");
      scheduleRender();
      vp.focus();
    });
    document.getElementById("btn-term-copy").addEventListener("click", () => {
      copyText(screen.toPlainText(), "Terminal output copied");
    });
    document.getElementById("btn-term-font-down").addEventListener("click", () => {
      fontSize = Math.max(10.5, fontSize - 1);
      applyFontSize();
    });
    document.getElementById("btn-term-font-up").addEventListener("click", () => {
      fontSize = Math.min(20, fontSize + 1);
      applyFontSize();
    });
    document.getElementById("btn-term-reconnect").addEventListener("click", () => {
      connect(null);
      vp.focus();
    });

    window.addEventListener("resize", () => {
      if (window.Sentinel.getRoute() === "terminal") sendResize();
    });

    window.Sentinel.onRouteChange((route) => {
      if (route === "terminal") {
        if (!connected && !ws) connect(null);
        setTimeout(() => {
          sendResize();
          vp.focus();
        }, 80);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", init);

  return { connect, executeCommand, openContainerShell };
})();
