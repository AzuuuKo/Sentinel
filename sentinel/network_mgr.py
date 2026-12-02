"""Host & Docker Container Network Topology Mapper."""

from __future__ import annotations

import json
import os
import socket
import subprocess
from typing import Any

from .docker_mgr import DockerManager


def _run_json(cmd: list[str], timeout: float = 4.0) -> Any:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=timeout)
        return json.loads(out)
    except Exception:
        return None


def _read_dns_servers() -> list[str]:
    servers: list[str] = []
    try:
        with open("/etc/resolv.conf", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if s.startswith("nameserver"):
                    parts = s.split()
                    if len(parts) >= 2:
                        servers.append(parts[1])
    except OSError:
        pass
    return servers


def _read_host_interfaces() -> list[dict[str, Any]]:
    raw = _run_json(["ip", "-j", "addr"])
    if not isinstance(raw, list):
        return []
    ifaces: list[dict[str, Any]] = []
    for item in raw:
        name = item.get("ifname", "")
        if not name or name.startswith("veth"):
            continue
        addrs = []
        for a in item.get("addr_info") or []:
            if a.get("family") in ("inet", "inet6"):
                addrs.append({
                    "family": a["family"],
                    "ip": a.get("local", ""),
                    "prefix": a.get("prefixlen", ""),
                })
        kind = "docker" if name.startswith(("docker", "br-")) else (
            "vpn" if name.startswith(("tailscale", "wg", "tun")) else (
                "loopback" if name == "lo" else "physical"
            )
        )
        ifaces.append({
            "name": name,
            "state": (item.get("operstate") or "UNKNOWN").upper(),
            "mac": item.get("address", ""),
            "mtu": item.get("mtu", 0),
            "kind": kind,
            "addresses": addrs,
        })
    order = {"physical": 0, "vpn": 1, "docker": 2, "loopback": 3}
    ifaces.sort(key=lambda i: (order.get(i["kind"], 9), i["name"]))
    return ifaces


def _read_routes() -> tuple[str, list[dict[str, str]]]:
    raw = _run_json(["ip", "-j", "route"])
    default_gw = ""
    routes: list[dict[str, str]] = []
    if isinstance(raw, list):
        for r in raw:
            dst = r.get("dst", "")
            gw = r.get("gateway", "")
            dev = r.get("dev", "")
            if dst == "default" and gw and not default_gw:
                default_gw = f"{gw} ({dev})"
            routes.append({
                "dst": dst,
                "gateway": gw or "direct",
                "dev": dev,
                "prefsrc": r.get("prefsrc", ""),
            })
    return default_gw, routes[:30]


def _read_neighbors() -> list[dict[str, str]]:
    raw = _run_json(["ip", "-j", "neigh"])
    if not isinstance(raw, list):
        return []
    neighbors: list[dict[str, str]] = []
    seen: set[str] = set()
    for n in raw:
        dst = n.get("dst", "")
        if not dst or ":" in dst or dst in seen:
            continue
        state_list = n.get("state") or []
        state = state_list[0] if state_list else "UNKNOWN"
        if state in ("FAILED", "INCOMPLETE"):
            continue
        dev = n.get("dev", "")
        if dev.startswith(("docker", "br-", "veth")):
            continue
        seen.add(dst)
        neighbors.append({
            "ip": dst,
            "mac": n.get("lladdr", ""),
            "dev": dev,
            "state": state,
        })
    return neighbors[:20]


class NetworkMapper:
    """Maps host interfaces, routes, Docker networks, and every container's IP & exposed ports."""

    def __init__(self, docker: DockerManager) -> None:
        self.docker = docker

    def _get_docker_networks(self, container_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        networks: list[dict[str, Any]] = []
        if not self.docker._socket_available():
            return networks
        try:
            st, raw = self.docker._api_request("GET", "/networks", timeout=4.0)
            if st != 200:
                return networks
            raw_nets = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            return networks

        for net in raw_nets:
            nid = (net.get("Id") or "")[:12]
            name = net.get("Name", nid)
            driver = net.get("Driver", "")
            ipam_cfg = (net.get("IPAM") or {}).get("Config") or []
            subnet = ipam_cfg[0].get("Subnet", "") if ipam_cfg else ""
            gateway = ipam_cfg[0].get("Gateway", "") if ipam_cfg else ""

            attached: list[dict[str, Any]] = []
            # Match containers via both network inspection and container metadata
            net_containers = net.get("Containers") or {}
            seen_ids: set[str] = set()
            for cid, cinfo in net_containers.items():
                seen_ids.add(cid)
                full_c = container_by_id.get(cid, {})
                attached.append({
                    "id": cid[:12],
                    "name": full_c.get("name") or cinfo.get("Name") or cid[:12],
                    "image": full_c.get("image", ""),
                    "state": full_c.get("state", "running"),
                    "ip": (cinfo.get("IPv4Address") or "").split("/")[0],
                    "mac": cinfo.get("MacAddress", ""),
                    "ports": full_c.get("ports", []),
                })

            # Also attach stopped containers that belong to this network
            for cid, c in container_by_id.items():
                if cid in seen_ids:
                    continue
                for cn in c.get("networks") or []:
                    if cn.get("name") == name:
                        attached.append({
                            "id": c["short_id"],
                            "name": c["name"],
                            "image": c.get("image", ""),
                            "state": c.get("state", "exited"),
                            "ip": cn.get("ip", ""),
                            "mac": "",
                            "ports": c.get("ports", []),
                        })

            attached.sort(key=lambda x: (0 if x["state"] == "running" else 1, x["name"]))
            networks.append({
                "id": nid,
                "name": name,
                "driver": driver,
                "subnet": subnet,
                "gateway": gateway,
                "containers": attached,
            })

        networks.sort(key=lambda n: (-len(n["containers"]), n["name"]))
        return networks

    def snapshot(self) -> dict[str, Any]:
        ifaces = _read_host_interfaces()
        default_gw, routes = _read_routes()
        dns = _read_dns_servers()

        dk = self.docker.list_containers(include_stats=False)
        containers = dk.get("containers", []) if dk.get("available") else []
        by_id = {c["id"]: c for c in containers}
        docker_nets = self._get_docker_networks(by_id)

        # Primary host IPv4
        host_ips = []
        for i in ifaces:
            if i["kind"] in ("physical", "vpn"):
                for a in i["addresses"]:
                    if a["family"] == "inet":
                        host_ips.append({"iface": i["name"], "ip": a["ip"], "kind": i["kind"]})

        published_ports: list[dict[str, Any]] = []
        for c in containers:
            for p in c.get("ports") or []:
                if "->" in p:
                    published_ports.append({
                        "container": c["name"],
                        "state": c["state"],
                        "mapping": p,
                    })

        return {
            "host": {
                "hostname": socket.gethostname(),
                "ips": host_ips,
                "gateway": default_gw or "-",
                "dns": dns,
            },
            "summary": {
                "interfaces": len(ifaces),
                "docker_networks": len(docker_nets),
                "mapped_containers": len(containers),
                "published_ports": len(published_ports),
                "lan_neighbors": len(_read_neighbors()),
            },
            "interfaces": ifaces,
            "routes": routes,
            "neighbors": _read_neighbors(),
            "docker_networks": docker_nets,
            "published_ports": published_ports,
            "docker_available": bool(dk.get("available")),
        }
