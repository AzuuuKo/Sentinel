"""Authenticated HTTP & WebSocket reverse proxy for Docker services inside Sentinel.

Allows accessing local-only container web UIs (Radarr, Sonarr, Prowlarr,
qBittorrent, Pi-hole, Posterizarr, Shelfmark, Chaptarr, Calibre-Web, etc.)
directly through Sentinel's existing HTTPS URL without Tailscale or exposing
additional public ports. Every request requires a valid Sentinel session.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import ssl
import zlib
from typing import Any
from urllib.parse import quote, urlparse

from ..modules.docker import DockerManager


# Hop-by-hop headers that must not be forwarded between client and upstream
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}

_REQUEST_STRIP = _HOP_BY_HOP | {
    "host",
    "content-length",
    "accept-encoding",
}

_RESPONSE_STRIP = _HOP_BY_HOP | {
    "content-length",
    "content-encoding",
    "strict-transport-security",
    "x-frame-options",
}

# Client-side path-prefix shim served same-origin at /svc/__shim.js (satisfies strict CSP script-src 'self')
PROXY_SHIM_JS = r"""/* SENTINEL Authenticated Service Proxy Path-Prefix Shim */
(function () {
  var sc = document.currentScript;
  if (!sc) {
    var all = document.getElementsByTagName("script");
    for (var i = 0; i < all.length; i++) {
      if (all[i].dataset && all[i].dataset.sentinelPrefix) {
        sc = all[i];
        break;
      }
    }
  }
  var PREFIX = (sc && sc.dataset && sc.dataset.sentinelPrefix) || "";
  if (!PREFIX || PREFIX === "/") return;
  if (PREFIX.endsWith("/")) PREFIX = PREFIX.slice(0, -1);

  var ORIGIN = window.location.origin;

  function hasPrefix(p) {
    return p === PREFIX || p.indexOf(PREFIX + "/") === 0 || p.indexOf(PREFIX + "?") === 0 || p.indexOf(PREFIX + "#") === 0;
  }

  function rewriteUrl(u) {
    if (typeof u !== "string" || !u) return u;
    if (u.indexOf("data:") === 0 || u.indexOf("blob:") === 0 || u.indexOf("mailto:") === 0 || u.indexOf("javascript:") === 0 || u.indexOf("#") === 0) {
      return u;
    }
    if (u.indexOf("//") === 0) return u;
    if (u.charAt(0) === "/") {
      return hasPrefix(u) ? u : PREFIX + u;
    }
    if (u.indexOf(ORIGIN + "/") === 0) {
      var rest = u.slice(ORIGIN.length);
      return hasPrefix(rest) ? u : ORIGIN + PREFIX + rest;
    }
    if (u.indexOf("ws://") === 0 || u.indexOf("wss://") === 0) {
      try {
        var parsed = new URL(u);
        if (parsed.host === window.location.host && !hasPrefix(parsed.pathname)) {
          parsed.pathname = PREFIX + parsed.pathname;
          return parsed.toString();
        }
      } catch (e) {}
    }
    return u;
  }

  // 1. Patch fetch()
  if (typeof window.fetch === "function") {
    var origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      try {
        if (typeof input === "string") {
          input = rewriteUrl(input);
        } else if (input instanceof URL) {
          input = new URL(rewriteUrl(input.toString()));
        } else if (typeof Request !== "undefined" && input instanceof Request) {
          var newUrl = rewriteUrl(input.url);
          if (newUrl !== input.url) {
            input = new Request(newUrl, input);
          }
        }
      } catch (e) {}
      return origFetch(input, init);
    };
  }

  // 2. Patch XMLHttpRequest.prototype.open()
  if (typeof XMLHttpRequest !== "undefined" && XMLHttpRequest.prototype.open) {
    var origOpen = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      var args = Array.prototype.slice.call(arguments);
      if (typeof url === "string") {
        args[1] = rewriteUrl(url);
      } else if (url instanceof URL) {
        args[1] = rewriteUrl(url.toString());
      }
      return origOpen.apply(this, args);
    };
  }

  // 3. Patch WebSocket
  if (typeof window.WebSocket === "function") {
    var OrigWS = window.WebSocket;
    function PatchedWS(url, protocols) {
      var target = typeof url === "string" ? rewriteUrl(url) : (url instanceof URL ? rewriteUrl(url.toString()) : url);
      return protocols !== undefined ? new OrigWS(target, protocols) : new OrigWS(target);
    }
    PatchedWS.prototype = OrigWS.prototype;
    PatchedWS.CONNECTING = OrigWS.CONNECTING;
    PatchedWS.OPEN = OrigWS.OPEN;
    PatchedWS.CLOSING = OrigWS.CLOSING;
    PatchedWS.CLOSED = OrigWS.CLOSED;
    window.WebSocket = PatchedWS;
  }

  // 4. Patch EventSource
  if (typeof window.EventSource === "function") {
    var OrigES = window.EventSource;
    function PatchedES(url, cfg) {
      var target = typeof url === "string" ? rewriteUrl(url) : url;
      return cfg !== undefined ? new OrigES(target, cfg) : new OrigES(target);
    }
    PatchedES.prototype = OrigES.prototype;
    window.EventSource = PatchedES;
  }

  // 5. Keep History API SPA transitions under PREFIX
  if (window.history) {
    ["pushState", "replaceState"].forEach(function (fn) {
      var orig = window.history[fn];
      if (typeof orig !== "function") return;
      window.history[fn] = function (state, title, url) {
        if (typeof url === "string") {
          url = rewriteUrl(url);
        } else if (url instanceof URL) {
          url = rewriteUrl(url.toString());
        }
        return orig.call(this, state, title, url);
      };
    });
  }

  // 6. Intercept dynamic setAttribute for root-relative src/href/action
  if (typeof Element !== "undefined" && Element.prototype.setAttribute) {
    var origSetAttr = Element.prototype.setAttribute;
    Element.prototype.setAttribute = function (name, value) {
      if (typeof name === "string" && typeof value === "string") {
        var low = name.toLowerCase();
        if (low === "href" || low === "src" || low === "action") {
          value = rewriteUrl(value);
        }
      }
      return origSetAttr.call(this, name, value);
    };
  }

  // 7. Capture root-relative link clicks and form submissions
  document.addEventListener("click", function (ev) {
    var el = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!el) return;
    var raw = el.getAttribute("href");
    if (raw && raw.charAt(0) === "/" && raw.indexOf("//") !== 0 && !hasPrefix(raw)) {
      el.setAttribute("href", PREFIX + raw);
    }
  }, true);

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form || !form.getAttribute) return;
    var raw = form.getAttribute("action");
    if (raw && raw.charAt(0) === "/" && raw.indexOf("//") !== 0 && !hasPrefix(raw)) {
      form.setAttribute("action", PREFIX + raw);
    }
  }, true);
})();
"""


def _strip_sentinel_cookie(cookie_header: str, sentinel_cookie_name: str) -> str:
    if not cookie_header:
        return ""
    kept: list[str] = []
    for part in cookie_header.split(";"):
        p = part.strip()
        if not p:
            continue
        k = p.split("=", 1)[0].strip()
        if k == sentinel_cookie_name:
            continue
        kept.append(p)
    return "; ".join(kept)


def _rewrite_set_cookie(raw_cookie: str, prefix: str, is_https: bool) -> str:
    """Scope upstream Set-Cookie headers to /svc/<name>/ so services never collide."""
    parts = [p.strip() for p in raw_cookie.split(";") if p.strip()]
    if not parts:
        return raw_cookie
    name_val = parts[0]
    attrs: list[str] = []
    has_path = False
    for attr in parts[1:]:
        low = attr.lower()
        if low.startswith("domain="):
            continue
        if low == "secure":
            if is_https:
                attrs.append("Secure")
            continue
        if low.startswith("path="):
            has_path = True
            p_val = attr.split("=", 1)[1].strip() or "/"
            if not p_val.startswith(prefix):
                if p_val == "/":
                    p_val = f"{prefix}/"
                elif p_val.startswith("/"):
                    p_val = f"{prefix}{p_val}"
                else:
                    p_val = f"{prefix}/{p_val}"
            attrs.append(f"Path={p_val}")
            continue
        attrs.append(attr)
    if not has_path:
        attrs.append(f"Path={prefix}/")
    return "; ".join([name_val, *attrs])


def _rewrite_location(loc: str, prefix: str, upstream_port: int) -> str:
    """Rewrite upstream Location redirects to remain inside /svc/<name>/."""
    if not loc:
        return loc
    # Already prefixed
    if loc == prefix or loc.startswith(prefix + "/") or loc.startswith(prefix + "?"):
        return loc
    # Root-relative path
    if loc.startswith("/") and not loc.startswith("//"):
        return f"{prefix}{loc}"
    # Absolute URL targeting local upstream (e.g. http://127.0.0.1:7878/login?returnUrl=%2F)
    parsed = urlparse(loc)
    if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost"):
        eff_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if eff_port == upstream_port:
            path = parsed.path or "/"
            if not path.startswith(prefix + "/") and path != prefix:
                path = f"{prefix}{path}" if path.startswith("/") else f"{prefix}/{path}"
            qs = f"?{parsed.query}" if parsed.query else ""
            frag = f"#{parsed.fragment}" if parsed.fragment else ""
            return f"{path}{qs}{frag}"
    return loc


def _rewrite_html(html: str, prefix: str) -> str:
    """Rewrite root-relative links, Arr urlBase, <base>, and inject the same-origin shim."""
    # 1. Rewrite <base href="/"> -> <base href="/svc/<name>/">
    html = re.sub(
        r'(<base\b[^>]*\bhref\s*=\s*)(["\'])/(?!/)([^"\']*)(["\'])',
        lambda m: (
            m.group(0)
            if ("/" + m.group(3)).startswith(prefix + "/") or ("/" + m.group(3)) == prefix
            else f'{m.group(1)}{m.group(2)}{prefix}/{m.group(3)}{m.group(4)}'
        ),
        html,
        flags=re.IGNORECASE,
    )

    # 2. Rewrite *Arr inline urlBase: '' -> urlBase: '/svc/<name>'
    html = re.sub(
        r"""(\burlBase\s*:\s*)(['"])\2""",
        rf"\1\2{prefix}\2",
        html,
    )

    # 3. Rewrite root-relative HTML attributes: href="/...", src="/...", action="/...", content="/..."
    def _attr_repl(m: re.Match[str]) -> str:
        lead, q, path_rest = m.group(1), m.group(2), m.group(3)
        full = "/" + path_rest
        if full == prefix or full.startswith(prefix + "/") or full.startswith("/svc/__shim.js"):
            return m.group(0)
        return f"{lead}{q}{prefix}{full}{q}"

    html = re.sub(
        r'(\b(?:href|src|action)\s*=\s*)(["\'])/(?!/)([^"\']*)\2',
        _attr_repl,
        html,
        flags=re.IGNORECASE,
    )
    html = re.sub(
        r'(<meta\b[^>]*\bcontent\s*=\s*)(["\'])/(?!/)([^"\']*)\2',
        _attr_repl,
        html,
        flags=re.IGNORECASE,
    )

    # 4. Inject same-origin shim script as first element in <head>
    shim_tag = f'<script src="/svc/__shim.js" data-sentinel-prefix="{prefix}"></script>'
    if 'data-sentinel-prefix="' not in html:
        if re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE):
            html = re.sub(r"(<head\b[^>]*>)", rf"\1{shim_tag}", html, count=1, flags=re.IGNORECASE)
        else:
            html = shim_tag + html

    return html


def _rewrite_css(css: str, prefix: str) -> str:
    """Rewrite root-relative url(/...) references inside stylesheets."""
    def _css_repl(m: re.Match[str]) -> str:
        quote_ch = m.group(1) or ""
        path_rest = m.group(2)
        full = "/" + path_rest
        if full == prefix or full.startswith(prefix + "/"):
            return m.group(0)
        return f"url({quote_ch}{prefix}{full}{quote_ch})"

    return re.sub(
        r"""url\(\s*(['"]?)/(?!/)([^)'"]+)\1\s*\)""",
        _css_repl,
        css,
        flags=re.IGNORECASE,
    )


def _rewrite_arr_init_json(text: str, prefix: str) -> str:
    """Rewrite *Arr /initialize.json urlBase and apiRoot fields cleanly."""
    try:
        obj = json.loads(text)
    except Exception:
        return text
    if not isinstance(obj, dict):
        return text
    changed = False
    if "urlBase" in obj and (obj["urlBase"] == "" or obj["urlBase"] == "/"):
        obj["urlBase"] = prefix
        changed = True
    if "apiRoot" in obj and isinstance(obj["apiRoot"], str) and obj["apiRoot"].startswith("/") and not obj["apiRoot"].startswith(prefix):
        obj["apiRoot"] = f"{prefix}{obj['apiRoot']}"
        changed = True
    if not changed:
        return text
    return json.dumps(obj, separators=(",", ":"))


def _decompress_body(body: bytes, encoding: str) -> bytes:
    enc = encoding.lower().strip()
    if not enc or enc == "identity":
        return body
    try:
        if enc == "gzip":
            return gzip.decompress(body)
        if enc == "deflate":
            return zlib.decompress(body)
    except Exception:
        pass
    return body


async def _read_upstream_http_response(
    reader: asyncio.StreamReader,
    method: str,
    max_body_bytes: int = 100 * 1024 * 1024,
) -> tuple[int, str, list[tuple[str, str]], bytes]:
    """Read a complete HTTP/1.x response from an upstream asyncio StreamReader."""
    status_raw = await asyncio.wait_for(reader.readline(), timeout=30.0)
    if not status_raw:
        raise ConnectionError("Empty response from upstream service")
    status_line = status_raw.decode("latin-1", errors="replace").strip()
    parts = status_line.split(" ", 2)
    status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 502
    reason = parts[2] if len(parts) >= 3 else "OK"

    resp_headers: list[tuple[str, str]] = []
    hdr_map: dict[str, str] = {}
    while True:
        line = await asyncio.wait_for(reader.readline(), timeout=15.0)
        if not line or line in (b"\r\n", b"\n"):
            break
        decoded = line.decode("latin-1", errors="replace").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            k_s, v_s = k.strip(), v.strip()
            resp_headers.append((k_s, v_s))
            hdr_map[k_s.lower()] = v_s

    if method == "HEAD" or status_code in (204, 304) or (100 <= status_code < 200):
        return status_code, reason, resp_headers, b""

    te = hdr_map.get("transfer-encoding", "").lower()
    if "chunked" in te:
        chunks: list[bytes] = []
        total = 0
        while True:
            size_line = await asyncio.wait_for(reader.readline(), timeout=30.0)
            if not size_line:
                break
            size_str = size_line.decode("latin-1", errors="replace").split(";", 1)[0].strip()
            if not size_str:
                continue
            chunk_size = int(size_str, 16)
            if chunk_size == 0:
                # Consume trailing CRLF / trailers
                while True:
                    tr = await asyncio.wait_for(reader.readline(), timeout=10.0)
                    if not tr or tr in (b"\r\n", b"\n"):
                        break
                break
            total += chunk_size
            if total > max_body_bytes:
                raise ValueError("Upstream response exceeds maximum size")
            data = await asyncio.wait_for(reader.readexactly(chunk_size), timeout=60.0)
            chunks.append(data)
            await asyncio.wait_for(reader.readline(), timeout=10.0)  # trailing CRLF
        return status_code, reason, resp_headers, b"".join(chunks)

    if "content-length" in hdr_map:
        cl = int(hdr_map["content-length"] or "0")
        if cl > max_body_bytes:
            raise ValueError("Upstream response exceeds maximum size")
        body = await asyncio.wait_for(reader.readexactly(cl), timeout=60.0) if cl > 0 else b""
        return status_code, reason, resp_headers, body

    # Connection: close framing — read until EOF
    chunks = []
    total = 0
    while True:
        chunk = await asyncio.wait_for(reader.read(65536), timeout=30.0)
        if not chunk:
            break
        total += len(chunk)
        if total > max_body_bytes:
            raise ValueError("Upstream response exceeds maximum size")
        chunks.append(chunk)
    return status_code, reason, resp_headers, b"".join(chunks)


class ServiceProxy:
    """Authenticated local reverse proxy for Docker container Web UIs."""

    def __init__(self, docker: DockerManager, session_cookie: str = "sentinel_session") -> None:
        self.docker = docker
        self.session_cookie = session_cookie
        self._ssl_ctx = ssl.create_default_context()
        self._ssl_ctx.check_hostname = False
        self._ssl_ctx.verify_mode = ssl.CERT_NONE

    def _open_upstream(self, scheme: str, port: int):
        ssl_arg = self._ssl_ctx if scheme == "https" else None
        return asyncio.open_connection("127.0.0.1", port, ssl=ssl_arg)

    async def handle_http(
        self,
        method: str,
        container_name: str,
        subpath: str,
        raw_query: str,
        headers: dict[str, str],
        body: bytes,
        is_https: bool,
        client_ip: str,
        writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        target = await loop.run_in_executor(None, self.docker.get_proxy_target, container_name)
        if not target:
            await self._send_error(
                writer,
                404,
                "Not Found",
                f"Service '{container_name}' was not found or has no local web port.",
            )
            return
        if target.get("state") != "running":
            await self._send_error(
                writer,
                503,
                "Service Unavailable",
                f"Container '{container_name}' is currently {target.get('state', 'stopped')}. Start it in Docker Fleet first.",
            )
            return

        scheme: str = target["scheme"]
        port: int = int(target["port"])
        default_path: str = target.get("path") or ""
        prefix = f"/svc/{quote(container_name, safe='')}"

        # If user hit /svc/<name> without trailing slash, or /svc/pihole/ when default_path is /admin
        if subpath == "":
            dest = f"{prefix}{default_path}/" if default_path and not default_path.endswith("/") else f"{prefix}{default_path or '/'}"
            if raw_query:
                dest += f"?{raw_query}"
            await self._send_raw(writer, 302, "Found", [("Location", dest)], b"")
            return

        if subpath == "/" and default_path and default_path != "/":
            dest = f"{prefix}{default_path}/" if not default_path.endswith("/") else f"{prefix}{default_path}"
            if raw_query:
                dest += f"?{raw_query}"
            await self._send_raw(writer, 302, "Found", [("Location", dest)], b"")
            return

        upstream_path = subpath if subpath.startswith("/") else f"/{subpath}"
        upstream_target = f"{upstream_path}?{raw_query}" if raw_query else upstream_path
        upstream_origin = f"{scheme}://127.0.0.1:{port}"

        # Build upstream request headers
        fwd_headers: list[tuple[str, str]] = [
            ("Host", f"127.0.0.1:{port}"),
            ("Connection", "close"),
            ("Accept-Encoding", "identity"),
            ("X-Forwarded-For", client_ip),
            ("X-Forwarded-Proto", "https" if is_https else "http"),
            ("X-Forwarded-Prefix", prefix),
            ("X-Script-Name", prefix),
        ]
        orig_host = headers.get("host", "")
        if orig_host:
            fwd_headers.append(("X-Forwarded-Host", orig_host))

        for k, v in headers.items():
            low = k.lower()
            if low in _REQUEST_STRIP or low in ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "x-forwarded-prefix", "x-script-name"):
                continue
            if low == "cookie":
                cleaned = _strip_sentinel_cookie(v, self.session_cookie)
                if cleaned:
                    fwd_headers.append(("Cookie", cleaned))
            elif low == "origin":
                fwd_headers.append(("Origin", upstream_origin))
            elif low == "referer":
                ref_p = urlparse(v)
                ref_path = ref_p.path or "/"
                if ref_path.startswith(prefix):
                    ref_path = ref_path[len(prefix):] or "/"
                ref_q = f"?{ref_p.query}" if ref_p.query else ""
                fwd_headers.append(("Referer", f"{upstream_origin}{ref_path}{ref_q}"))
            else:
                fwd_headers.append((k, v))

        if body or method in ("POST", "PUT", "PATCH"):
            fwd_headers.append(("Content-Length", str(len(body))))

        req_head = (
            f"{method} {upstream_target} HTTP/1.1\r\n"
            + "\r\n".join(f"{k}: {v}" for k, v in fwd_headers)
            + "\r\n\r\n"
        ).encode("latin-1", errors="replace")

        up_writer: asyncio.StreamWriter | None = None
        try:
            up_reader, up_writer = await asyncio.wait_for(self._open_upstream(scheme, port), timeout=10.0)
            up_writer.write(req_head)
            if body:
                up_writer.write(body)
            await up_writer.drain()

            status_code, reason, resp_headers, resp_body = await _read_upstream_http_response(up_reader, method)
        except Exception as exc:
            await self._send_error(
                writer,
                502,
                "Bad Gateway",
                f"Could not reach '{container_name}' on {scheme}://127.0.0.1:{port}: {exc}",
            )
            return
        finally:
            if up_writer is not None:
                try:
                    up_writer.close()
                    await up_writer.wait_closed()
                except Exception:
                    pass

        # Inspect Content-Type & Content-Encoding
        content_type = ""
        content_encoding = ""
        for k, v in resp_headers:
            kl = k.lower()
            if kl == "content-type":
                content_type = v
            elif kl == "content-encoding":
                content_encoding = v

        ct_low = content_type.lower()
        is_html = "text/html" in ct_low
        is_css = "text/css" in ct_low
        is_init_json = (
            ("application/json" in ct_low or "text/json" in ct_low)
            and upstream_path.rstrip("/").endswith("/initialize.json")
        )

        if content_encoding and (is_html or is_css or is_init_json):
            resp_body = _decompress_body(resp_body, content_encoding)
            content_encoding = ""

        if resp_body:
            if is_html:
                text = resp_body.decode("utf-8", errors="replace")
                text = _rewrite_html(text, prefix)
                resp_body = text.encode("utf-8")
            elif is_css:
                text = resp_body.decode("utf-8", errors="replace")
                text = _rewrite_css(text, prefix)
                resp_body = text.encode("utf-8")
            elif is_init_json:
                text = resp_body.decode("utf-8", errors="replace")
                text = _rewrite_arr_init_json(text, prefix)
                resp_body = text.encode("utf-8")

        out_headers: list[tuple[str, str]] = []
        for k, v in resp_headers:
            kl = k.lower()
            if kl in _RESPONSE_STRIP:
                continue
            if kl == "location":
                out_headers.append(("Location", _rewrite_location(v, prefix, port)))
            elif kl == "set-cookie":
                out_headers.append(("Set-Cookie", _rewrite_set_cookie(v, prefix, is_https)))
            else:
                out_headers.append((k, v))

        if content_encoding:
            out_headers.append(("Content-Encoding", content_encoding))

        await self._send_raw(writer, status_code, reason, out_headers, b"" if method == "HEAD" else resp_body)

    async def handle_ws(
        self,
        container_name: str,
        subpath: str,
        raw_query: str,
        headers: dict[str, str],
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        """Transparent bidirectional WebSocket proxy to a local Docker container."""
        loop = asyncio.get_running_loop()
        target = await loop.run_in_executor(None, self.docker.get_proxy_target, container_name)
        if not target or target.get("state") != "running":
            await self._send_error(client_writer, 503, "Service Unavailable", f"Service '{container_name}' unavailable")
            return

        scheme: str = target["scheme"]
        port: int = int(target["port"])
        upstream_path = subpath if subpath.startswith("/") else f"/{subpath}"
        upstream_target = f"{upstream_path}?{raw_query}" if raw_query else upstream_path
        upstream_origin = f"{scheme}://127.0.0.1:{port}"

        fwd: list[tuple[str, str]] = [
            ("Host", f"127.0.0.1:{port}"),
            ("Connection", "Upgrade"),
            ("Upgrade", headers.get("upgrade", "websocket")),
        ]
        for k, v in headers.items():
            low = k.lower()
            if low in ("host", "connection", "upgrade"):
                continue
            if low == "cookie":
                cleaned = _strip_sentinel_cookie(v, self.session_cookie)
                if cleaned:
                    fwd.append(("Cookie", cleaned))
            elif low == "origin":
                fwd.append(("Origin", upstream_origin))
            else:
                fwd.append((k, v))

        req = (
            f"GET {upstream_target} HTTP/1.1\r\n"
            + "\r\n".join(f"{k}: {v}" for k, v in fwd)
            + "\r\n\r\n"
        ).encode("latin-1", errors="replace")

        up_writer: asyncio.StreamWriter | None = None
        try:
            up_reader, up_writer = await asyncio.wait_for(self._open_upstream(scheme, port), timeout=10.0)
            up_writer.write(req)
            await up_writer.drain()

            # Read and forward upstream handshake response headers verbatim
            hs_lines: list[bytes] = []
            while True:
                line = await asyncio.wait_for(up_reader.readline(), timeout=15.0)
                if not line:
                    return
                hs_lines.append(line)
                if line in (b"\r\n", b"\n"):
                    break
            client_writer.write(b"".join(hs_lines))
            await client_writer.drain()

            if not hs_lines[0].startswith(b"HTTP/1.1 101"):
                return

            async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
                try:
                    while True:
                        chunk = await src.read(32768)
                        if not chunk:
                            break
                        dst.write(chunk)
                        await dst.drain()
                except Exception:
                    pass

            t1 = asyncio.create_task(_pipe(client_reader, up_writer))
            t2 = asyncio.create_task(_pipe(up_reader, client_writer))
            done, pending = await asyncio.wait([t1, t2], return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        except Exception:
            pass
        finally:
            if up_writer is not None:
                try:
                    up_writer.close()
                    await up_writer.wait_closed()
                except Exception:
                    pass

    async def _send_raw(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        headers: list[tuple[str, str]],
        body: bytes,
    ) -> None:
        hdr_lines = [f"HTTP/1.1 {status} {reason}"]
        for k, v in headers:
            hdr_lines.append(f"{k}: {v}")
        hdr_lines.append(f"Content-Length: {len(body)}")
        hdr_lines.append("Connection: close")
        raw = ("\r\n".join(hdr_lines) + "\r\n\r\n").encode("latin-1", errors="replace") + body
        writer.write(raw)
        await writer.drain()

    async def _send_error(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        message: str,
    ) -> None:
        safe_msg = (
            message.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        html = (
            "<!doctype html><html><head><meta charset='utf-8'><title>Sentinel Proxy</title>"
            "<style>body{background:#060712;color:#eef2ff;font-family:system-ui,sans-serif;"
            "display:grid;place-items:center;min-height:100vh;margin:0;padding:20px}"
            ".box{max-width:520px;background:#10152c;border:1px solid rgba(255,46,151,.4);"
            "border-radius:16px;padding:24px;box-shadow:0 16px 40px rgba(0,0,0,.5)}"
            "h1{margin:0 0 8px;font-size:18px;color:#ff62b4}p{margin:0 0 16px;color:#9aa7cf;font-size:13.5px}"
            "a{display:inline-block;padding:8px 14px;border-radius:10px;background:linear-gradient(135deg,#2563eb,#00d4ff);"
            "color:#031018;font-weight:700;text-decoration:none;font-size:13px}</style></head>"
            f"<body><div class='box'><h1>{status} {reason}</h1><p>{safe_msg}</p>"
            "<a href='/docker'>&#8592; Back to Docker Fleet</a></div></body></html>"
        ).encode("utf-8")
        await self._send_raw(
            writer,
            status,
            reason,
            [("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store")],
            html,
        )
