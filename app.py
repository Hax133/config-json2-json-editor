# app.py
import json
import copy
import io
import zipfile
import ipaddress
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import streamlit as st

try:
    from jsonschema import Draft202012Validator
except Exception:
    Draft202012Validator = None


APP_TITLE = "config-json2 Json Editor"

STAGES = [
    ("nodes", "节点"),
    ("links", "链路"),
    ("internet", "Internet 栈"),
    ("ipv4Network", "IPv4 地址"),
    ("ipv6Network", "IPv6 地址"),
    ("ipv4RoutingProtocol", "IPv4 路由"),
    ("ipv6RoutingProtocol", "IPv6 路由"),
    ("mobility", "移动性"),
    ("applications", "业务"),
    ("simulator", "仿真器"),
    ("io", "保存与导出"),
]

DEFAULT_EXPORT_FILENAMES = {
    "nodes": "nodes.json",
    "links": "links.json",
    "internet": "internet-stack.json",
    "ipv4Network": "ipv4-network.json",
    "ipv6Network": "ipv6-network.json",
    "ipv4RoutingProtocol": "ipv4-routing-protocol.json",
    "ipv6RoutingProtocol": "ipv6-routing-protocol.json",
    "mobility": "mobility.json",
    "applications": "applications.json",
    "simulator": "simulator.json",
}


# ---------------------------
# Basic utils
# ---------------------------
def dense_css():
    st.markdown(
        """
<style>
/* 版心 + 顶部留白，避免 Streamlit Cloud 顶栏遮挡 */
.block-container {max-width: 1100px; padding-top: 2.35rem; padding-bottom: 0.9rem;}
h1 {margin-top: 0.25rem;}

/* 间距更紧凑 */
div[data-testid="stVerticalBlock"] {gap: 0.35rem;}
div[data-testid="stHorizontalBlock"] {gap: 0.55rem;}
section[data-testid="stSidebar"] .block-container {padding-top: 0.75rem;}

/* pill 显示：label + 灰底值 */
.pill {display:flex; align-items:center; gap:0.4rem; line-height:1.15rem; flex-wrap:wrap;}
.pill .k {font-size:0.82rem; opacity:0.75;}
.pill .v {background: rgba(128,128,128,0.16); padding:0.08rem 0.48rem; border-radius:0.45rem;
          font-weight:600; font-size:0.88rem; font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;}
.smallHint {font-size:0.84rem; opacity:0.78;}

/* 按钮尽量单行 */
.stButton>button {white-space: nowrap;}

/* 避免按钮文字换行 */
button[kind="secondary"] p, button[kind="primary"] p {white-space: nowrap;}
</style>
""",
        unsafe_allow_html=True,
    )


def spacer(h: float = 0.35):
    st.markdown(f"<div style='height:{h}rem;'></div>", unsafe_allow_html=True)


def pill(label: str, value: Any):
    st.markdown(
        f"<div class='pill'><span class='k'>{label}：</span><span class='v'>{value}</span></div>",
        unsafe_allow_html=True,
    )


def load_json(p: Path) -> Any:
    with p.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(p: Path, obj: Any):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def to_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")


def validate_with_schema(data: Dict[str, Any], schema: Dict[str, Any]) -> List[str]:
    if Draft202012Validator is None:
        return ["未安装 jsonschema，已跳过。"]
    v = Draft202012Validator(schema)
    errs = sorted(v.iter_errors(data), key=lambda e: list(e.path))
    out = []
    for e in errs[:80]:
        path = "/".join(str(x) for x in e.path)
        out.append(f"{path}: {e.message}")
    if len(errs) > 80:
        out.append(f"... 还有 {len(errs)-80} 条")
    return out


# ---------------------------
# Schema-driven required check (treat empty string as missing)
# ---------------------------
DEFAULT_SCHEMA_PATH = "unified-schema-no-ref.json"


def _schema_pick_oneof(oneofs: List[Dict[str, Any]], inst: Any) -> Dict[str, Any]:
    """Pick a oneOf schema by matching inst['type'] const/enum when possible."""
    if not isinstance(inst, dict):
        return oneofs[0] if oneofs else {}
    tval = inst.get("type")
    if tval is None:
        return oneofs[0] if oneofs else {}
    for s in oneofs:
        tprop = (s.get("properties", {}) or {}).get("type", {}) or {}
        if "const" in tprop and tprop["const"] == tval:
            return s
        if "enum" in tprop and isinstance(tprop["enum"], list) and tval in tprop["enum"]:
            return s
    return oneofs[0] if oneofs else {}


def _json_path(segs: List[Any]) -> str:
    out = ""
    for s in segs:
        if isinstance(s, int):
            out += f"[{s}]"
        else:
            out += ("." if out else "") + str(s)
    return out or "$"


def schema_required_errors(inst: Any, schema: Dict[str, Any], segs: Optional[List[Any]] = None) -> List[str]:
    """Return a list of 'required' violations based on JSON schema.

    - Uses schema['required']
    - Treats empty string for required string fields as missing
    - Checks minItems for arrays
    - Handles oneOf by selecting the best match using inst['type']
    """
    if segs is None:
        segs = []
    if not isinstance(schema, dict):
        return []

    errs: List[str] = []

    # allOf: validate each sub schema
    if "allOf" in schema and isinstance(schema.get("allOf"), list):
        for sub in schema["allOf"]:
            errs.extend(schema_required_errors(inst, sub, segs))

    # oneOf: choose by type const
    if "oneOf" in schema and isinstance(schema.get("oneOf"), list):
        picked = _schema_pick_oneof(schema["oneOf"], inst)
        return errs + schema_required_errors(inst, picked, segs)

    stype = schema.get("type")
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}

    # object
    if stype == "object" or props:
        if not isinstance(inst, dict):
            return errs
        required = schema.get("required") if isinstance(schema.get("required"), list) else []
        for k in required:
            if k not in inst or inst.get(k) is None:
                errs.append(f"{_json_path(segs + [k])}: 必填项不能为空")
                continue
            v = inst.get(k)
            # treat empty string as missing for required string
            if isinstance(v, str) and v.strip() == "":
                errs.append(f"{_json_path(segs + [k])}: 必填项不能为空")

        # minItems for array properties
        for k, ps in props.items():
            if not isinstance(ps, dict):
                continue
            if "minItems" in ps and k in inst and isinstance(inst.get(k), list):
                try:
                    mi = int(ps.get("minItems", 0))
                except Exception:
                    mi = 0
                if mi > 0 and len(inst.get(k, [])) < mi:
                    errs.append(f"{_json_path(segs + [k])}: 至少需要 {mi} 个条目")

        # recurse through present properties
        for k, ps in props.items():
            if k in inst:
                errs.extend(schema_required_errors(inst.get(k), ps, segs + [k]))
        return errs

    # array
    if stype == "array" or "items" in schema:
        if inst is None:
            return errs
        if not isinstance(inst, list):
            return errs
        if "minItems" in schema:
            try:
                mi = int(schema.get("minItems", 0))
            except Exception:
                mi = 0
            if mi > 0 and len(inst) < mi:
                errs.append(f"{_json_path(segs)}: 至少需要 {mi} 个条目")
        item_schema = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        for i, item in enumerate(inst):
            errs.extend(schema_required_errors(item, item_schema, segs + [i]))
        return errs

    return errs


def load_unified_schema(path: str = DEFAULT_SCHEMA_PATH) -> Dict[str, Any]:
    if "unified_schema_cache" not in st.session_state:
        st.session_state.unified_schema_cache = {}
    cache: Dict[str, Any] = st.session_state.unified_schema_cache
    if path in cache:
        return cache[path]
    p = Path(path)
    if not p.exists():
        cache[path] = {}
        return {}
    cache[path] = load_json(p)
    return cache[path]


def stage_schema(schema: Dict[str, Any], stage_key: str) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    props = schema.get("properties", {}) if isinstance(schema.get("properties"), dict) else {}
    return props.get(stage_key, {}) if isinstance(props.get(stage_key, {}), dict) else {}


def opt_label(label: str, parent_schema: Dict[str, Any], prop: str) -> str:
    """Append '（可选）' when prop is NOT required by parent_schema."""
    req = parent_schema.get("required") if isinstance(parent_schema.get("required"), list) else []
    if prop in req:
        return label
    return f"{label}（可选）"



def new_id(existing: List[Dict[str, Any]], key: str) -> int:
    mx = -1
    for it in existing:
        if isinstance(it, dict) and isinstance(it.get(key), int):
            mx = max(mx, it[key])
    return mx + 1


def pick_unused_from_candidates(candidates: List[int], used: Set[int]) -> Optional[int]:
    """Return the smallest candidate not in used; if none, return None."""
    for c in sorted([int(x) for x in candidates if isinstance(x, int)]):
        if c not in used:
            return c
    return None


def new_app_id_for_node(apps: List[Dict[str, Any]], node_id: int) -> int:
    """applicationId is unique per nodeId: max(existing)+1"""
    nid = int(node_id)
    mx = -1
    for it in apps:
        if isinstance(it, dict) and int(it.get("nodeId", -1)) == nid and isinstance(it.get("applicationId"), int):
            mx = max(mx, int(it["applicationId"]))
    return mx + 1


def ensure_ns3_type_name(s: Any) -> str:
    """Normalize ns-3 TypeId-like strings.
    If user enters plain class name (e.g., AdhocWifiMac) we convert to ns3::AdhocWifiMac.
    """
    if s is None:
        return ""
    t = str(s).strip()
    if not t:
        return ""
    if t.startswith("ns3::"):
        return t
    # keep other namespaces/custom types
    if "::" in t:
        return t
    return "ns3::" + t



# ---------------------------
# Model helpers
# ---------------------------
def default_internet_stack() -> Dict[str, Any]:
    # 与 unified-schema-no-ref.json 对齐（均为可选字段，但这里给默认值方便编辑）
    return {
        "enableGlobalRouting": False,
        "ipv4": {
            "defaultTtl": 64,
            "ipForward": False,
            "weakEsModel": False,
            "sendIcmpRedirect": True,
            "enableMtuDiscovery": True,
            "fragmentExpirationTimeout": "60s",
            "mtuDiscoverTimeout": "10s",
            "routeCacheTimeout": "10s",
            "enableChecksum": True,
        },
        "ipv6": {
            "defaultTtl": 64,
            "ipForward": False,
            "sendIcmpv6Redirect": True,
            "enableMtuDiscovery": True,
            "fragmentExpirationTimeout": "60s",
            "mtuDiscoverTimeout": "10s",
            "routeCacheTimeout": "10s",
            "enableChecksum": True,
            "disableIcmpv6": False,
            "enableNdCache": True,
        },
        "tcp": {
            "sendBufferSize": 131072,
            "receiveBufferSize": 131072,
            "variant": "ns3::TcpNewReno",
            "initialCwnd": 10,
            "segmentSize": 1448,
            "maxCwnd": 0,
            "slowStartThreshold": 0,
            "retransmitTimeout": "1s",
            "enableSack": True,
            "enableDelayedAck": True,
            "enableNagle": True,
            "enableKeepAlive": False,
        },
        "udp": {
            "sendBufferSize": 65536,
            "receiveBufferSize": 65536,
            "packetSize": 1472,
            "dataRate": "0bps",
            "enableChecksum": True,
            "enableBroadcast": True,
            "enableMulticast": True,
        },
    }


def default_data() -> Dict[str, Any]:
    return {
        "nodes": [],
        "links": [],
        "internet": default_internet_stack(),
        "ipv4Network": [],
        "ipv6Network": [],
        "ipv4RoutingProtocol": [],
        "ipv6RoutingProtocol": [],
        "mobility": [],
        "applications": [],
        "simulator": {
            "simName": "sim",
            "duration": "10s",
            "seed": 1,
            "run": 1,
            "log": [],
            "flowMonitorTimes": [],
        },
    }


def node_ids(data: Dict[str, Any]) -> List[int]:
    ns = data.get("nodes", [])
    out = []
    if isinstance(ns, list):
        for n in ns:
            if isinstance(n, dict) and isinstance(n.get("nodeId"), int):
                out.append(n["nodeId"])
    return sorted(set(out))


def netdevice_key(link_id: int, node_id: int) -> str:
    return f"{link_id}:{node_id}"


def parse_netdevice_key(k: str) -> Tuple[int, int]:
    a, b = k.split(":")
    return int(a), int(b)


def nd_label(k: str) -> str:
    l, n = parse_netdevice_key(k)
    return f"linkId {l}  nodeId {n}"


def all_netdevices_from_links(data: Dict[str, Any]) -> List[str]:
    out: Set[str] = set()
    for link in data.get("links", []) or []:
        if not isinstance(link, dict):
            continue
        link_id = link.get("linkId")
        if not isinstance(link_id, int):
            continue
        for nd in link.get("netDevices", []) or []:
            if isinstance(nd, dict) and isinstance(nd.get("nodeId"), int):
                out.add(netdevice_key(link_id, nd["nodeId"]))
    return sorted(out, key=lambda x: parse_netdevice_key(x))


def used_netdevices_in_ipv4(data: Dict[str, Any]) -> Set[str]:
    used: Set[str] = set()
    for s in data.get("ipv4Network", []) or []:
        if not isinstance(s, dict):
            continue
        for nd in s.get("netDeviceIds", []) or []:
            if isinstance(nd, dict) and isinstance(nd.get("linkId"), int) and isinstance(nd.get("nodeId"), int):
                used.add(netdevice_key(nd["linkId"], nd["nodeId"]))
        for fx in s.get("fixed", []) or []:
            nd = (fx or {}).get("netDeviceId", {})
            if isinstance(nd, dict) and isinstance(nd.get("linkId"), int) and isinstance(nd.get("nodeId"), int):
                used.add(netdevice_key(nd["linkId"], nd["nodeId"]))
    return used


def used_netdevices_in_ipv6(data: Dict[str, Any]) -> Set[str]:
    used: Set[str] = set()
    for s in data.get("ipv6Network", []) or []:
        if not isinstance(s, dict):
            continue
        for nd in s.get("netDeviceIds", []) or []:
            if isinstance(nd, dict) and isinstance(nd.get("linkId"), int) and isinstance(nd.get("nodeId"), int):
                used.add(netdevice_key(nd["linkId"], nd["nodeId"]))
        for fx in s.get("fixed", []) or []:
            nd = (fx or {}).get("netDeviceId", {})
            if isinstance(nd, dict) and isinstance(nd.get("linkId"), int) and isinstance(nd.get("nodeId"), int):
                used.add(netdevice_key(nd["linkId"], nd["nodeId"]))
    return used


def cascade_remove_netdevice(data: Dict[str, Any], link_id: int, node_id: int):
    """Remove all references to a given netDeviceId across sections."""
    k = netdevice_key(int(link_id), int(node_id))

    # ipv4Network
    for s in (data.get("ipv4Network", []) or []):
        if not isinstance(s, dict):
            continue
        nds = s.get("netDeviceIds", []) or []
        if isinstance(nds, list):
            s["netDeviceIds"] = [
                nd
                for nd in nds
                if not (
                    isinstance(nd, dict)
                    and netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)) == k
                )
            ]
        fx = s.get("fixed", []) or []
        if isinstance(fx, list):
            s["fixed"] = [
                it
                for it in fx
                if not (
                    isinstance(it, dict)
                    and isinstance(it.get("netDeviceId"), dict)
                    and netdevice_key(it["netDeviceId"].get("linkId", -1), it["netDeviceId"].get("nodeId", -1)) == k
                )
            ]

    # ipv6Network
    for s in (data.get("ipv6Network", []) or []):
        if not isinstance(s, dict):
            continue
        nds = s.get("netDeviceIds", []) or []
        if isinstance(nds, list):
            s["netDeviceIds"] = [
                nd
                for nd in nds
                if not (
                    isinstance(nd, dict)
                    and netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)) == k
                )
            ]
        fx = s.get("fixed", []) or []
        if isinstance(fx, list):
            s["fixed"] = [
                it
                for it in fx
                if not (
                    isinstance(it, dict)
                    and isinstance(it.get("netDeviceId"), dict)
                    and netdevice_key(it["netDeviceId"].get("linkId", -1), it["netDeviceId"].get("nodeId", -1)) == k
                )
            ]

    # applications socket.netDeviceId（迁移：旧 remote.netDeviceId）
    for app in (data.get("applications", []) or []):
        if not isinstance(app, dict):
            continue
        # 兼容旧格式：remote.netDeviceId -> socket.netDeviceId
        remote = app.get("remote")
        if isinstance(remote, dict) and isinstance(remote.get("netDeviceId"), dict):
            sock = app.get("socket", {}) if isinstance(app.get("socket"), dict) else {}
            sock.setdefault("netDeviceId", remote.get("netDeviceId"))
            app["socket"] = sock
            app.pop("remote", None)

        sock = app.get("socket")
        if not isinstance(sock, dict):
            continue
        nd = sock.get("netDeviceId")
        if isinstance(nd, dict) and netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)) == k:
            sock.pop("netDeviceId", None)
            app["socket"] = sock


def cascade_remove_node(data: Dict[str, Any], node_id: int):
    """When a node is deleted, clean all related entries (links/networks/routing/mob/applications)."""
    nid = int(node_id)

    # links.netDevices
    for link in (data.get("links", []) or []):
        if not isinstance(link, dict):
            continue
        lid = int(link.get("linkId", -1))
        nds = link.get("netDevices", []) or []
        if isinstance(nds, list):
            kept = []
            for nd in nds:
                if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                    cascade_remove_netdevice(data, lid, nid)
                    continue
                kept.append(nd)
            link["netDevices"] = kept

    # routing protocol entries
    for rk in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
        lst = data.get(rk, []) or []
        if isinstance(lst, list):
            data[rk] = [it for it in lst if not (isinstance(it, dict) and int(it.get("nodeId", -1)) == nid)]

    # mobility
    mob = data.get("mobility", []) or []
    if isinstance(mob, list):
        data["mobility"] = [it for it in mob if not (isinstance(it, dict) and int(it.get("nodeId", -1)) == nid)]

    # applications
    apps = data.get("applications", []) or []
    if isinstance(apps, list):
        data["applications"] = [it for it in apps if not (isinstance(it, dict) and int(it.get("nodeId", -1)) == nid)]


def cascade_remove_link(data: Dict[str, Any], link_id: int):
    """When a link is deleted, clean all related references (networks/routes/apps)."""
    lid = int(link_id)

    # remove netDevice references for this link in networks
    for s in (data.get("ipv4Network", []) or []):
        if not isinstance(s, dict):
            continue
        nds = s.get("netDeviceIds", []) or []
        if isinstance(nds, list):
            s["netDeviceIds"] = [nd for nd in nds if not (isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid)]
        fx = s.get("fixed", []) or []
        if isinstance(fx, list):
            s["fixed"] = [
                it for it in fx if not (isinstance(it, dict) and isinstance(it.get("netDeviceId"), dict) and int(it["netDeviceId"].get("linkId", -1)) == lid)
            ]

    for s in (data.get("ipv6Network", []) or []):
        if not isinstance(s, dict):
            continue
        nds = s.get("netDeviceIds", []) or []
        if isinstance(nds, list):
            s["netDeviceIds"] = [nd for nd in nds if not (isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid)]
        fx = s.get("fixed", []) or []
        if isinstance(fx, list):
            s["fixed"] = [
                it for it in fx if not (isinstance(it, dict) and isinstance(it.get("netDeviceId"), dict) and int(it["netDeviceId"].get("linkId", -1)) == lid)
            ]

    # remove static routes pointing to this link
    for rk in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
        entries = data.get(rk, []) or []
        if not isinstance(entries, list):
            continue
        list_key = "ipv4RoutingList" if rk == "ipv4RoutingProtocol" else "ipv6RoutingList"
        for ent in entries:
            if not isinstance(ent, dict):
                continue
            protos = ent.get(list_key, []) or []
            if not isinstance(protos, list):
                continue
            for p in protos:
                if not isinstance(p, dict) or p.get("type") != "static":
                    continue
                routes = p.get("routes", []) or []
                if isinstance(routes, list):
                    p["routes"] = [r for r in routes if not (isinstance(r, dict) and int(r.get("nextLinkId", -1)) == lid)]

    # applications socket.netDeviceId（迁移：旧 remote.netDeviceId）
    for app in (data.get("applications", []) or []):
        if not isinstance(app, dict):
            continue
        # 兼容旧格式：remote.netDeviceId -> socket.netDeviceId
        remote = app.get("remote")
        if isinstance(remote, dict) and isinstance(remote.get("netDeviceId"), dict):
            sock = app.get("socket", {}) if isinstance(app.get("socket"), dict) else {}
            sock.setdefault("netDeviceId", remote.get("netDeviceId"))
            app["socket"] = sock
            app.pop("remote", None)

        sock = app.get("socket")
        if not isinstance(sock, dict):
            continue
        nd = sock.get("netDeviceId")
        if isinstance(nd, dict) and netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)) == k:
            sock.pop("netDeviceId", None)
            app["socket"] = sock


def mask_to_prefix(mask: str) -> Optional[int]:
    try:
        return ipaddress.IPv4Network(f"0.0.0.0/{mask}").prefixlen
    except Exception:
        return None


def prefix_to_mask(prefix: int) -> str:
    return str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)


def compute_ipv4_base(fixed_count: int) -> str:
    return f"0.0.0.{max(1, fixed_count + 1)}"


def ipv4_add(subnet_cidr: str, offset: int) -> str:
    try:
        net = ipaddress.IPv4Network(subnet_cidr, strict=False)
        return str(ipaddress.IPv4Address(int(net.network_address) + offset))
    except Exception:
        return ""


# ---------------------------
# Navigation state
# ---------------------------
def current_stage() -> int:
    return int(st.session_state.get("stage_idx", 0))


def set_stage(idx: int):
    st.session_state.stage_idx = int(max(0, min(idx, len(STAGES) - 1)))


def max_reached() -> int:
    return int(st.session_state.get("max_stage_reached", 0))


def set_max_reached(v: int):
    st.session_state.max_stage_reached = int(max(st.session_state.get("max_stage_reached", 0), v))


def next_stage_idx(data: Dict[str, Any], idx: int) -> int:
    nxt = min(idx + 1, len(STAGES) - 1)
    if data.get("internet", {}).get("enableGlobalRouting", False):
        keys = [k for k, _ in STAGES]
        if keys[nxt] in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
            while nxt < len(STAGES) and keys[nxt] in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
                nxt += 1
            nxt = min(nxt, len(STAGES) - 1)
    return nxt


def prev_stage_idx(data: Dict[str, Any], idx: int) -> int:
    prv = max(idx - 1, 0)
    if data.get("internet", {}).get("enableGlobalRouting", False):
        keys = [k for k, _ in STAGES]
        if keys[idx] == "mobility" and keys[prv] in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
            while prv >= 0 and keys[prv] in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
                prv -= 1
            prv = max(prv, 0)
    return prv


def render_stepper():
    st.sidebar.caption("流程（只能跳到已完成阶段）")
    mr = max_reached()
    for i, (_, name) in enumerate(STAGES):
        dot = "●" if i <= mr else "○"
        disabled = i > mr
        if st.sidebar.button(f"{dot} {name}", key=f"step.{i}", disabled=disabled, use_container_width=True):
            set_stage(i)
            st.rerun()
        if i != len(STAGES) - 1:
            st.sidebar.markdown("<div style='margin-left:10px; line-height:10px;'>│</div>", unsafe_allow_html=True)


# ---------------------------
# Stage validations (lightweight)
# ---------------------------
def stage_validate(key: str, data: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    nids = node_ids(data)
    nset = set(nids)

    if key == "nodes":
        if len(nids) == 0:
            errs.append("至少需要 1 个节点。")
        seen = set()
        for n in data.get("nodes", []) or []:
            if not isinstance(n, dict):
                continue
            nid = n.get("nodeId")
            if nid in seen:
                errs.append("nodeId 不能重复。")
                break
            seen.add(nid)

    elif key == "links":
        links = data.get("links", []) or []
        seen_lid: Set[int] = set()
        if len(links) == 0:
            errs.append("至少需要 1 条 link。")
        for link in links:
            if not isinstance(link, dict):
                continue
            link_id = link.get("linkId")
            if isinstance(link_id, int):
                if link_id in seen_lid:
                    errs.append("linkId 不能重复。")
                    break
                seen_lid.add(link_id)
            if not isinstance(link_id, int):
                errs.append("linkId 必须是整数。")
                continue
            t = link.get("type")
            nds = link.get("netDevices", []) or []
            if t in ("p2p", "csma") and len(nds) < 2:
                errs.append(f"linkId {link_id}：{t} 至少需要 2 个 netDevice。")
            if t == "wifi" and len(nds) < 1:
                errs.append(f"linkId {link_id}：wifi 至少需要 1 个 netDevice。")
            used = set()
            for nd in nds:
                if not isinstance(nd, dict):
                    continue
                nid = nd.get("nodeId")
                if nid not in nset:
                    errs.append(f"linkId {link_id}：nodeId {nid} 不存在于 Nodes。")
                if nid in used:
                    errs.append(f"linkId {link_id}：nodeId 不能重复。")
                    break
                used.add(nid)

    elif key == "ipv4Network":
        all_nd = set(all_netdevices_from_links(data))
        used: Set[str] = set()
        nets: List[Tuple[int, Optional[ipaddress.IPv4Network]]] = []
        for si, s in enumerate(data.get("ipv4Network", []) or []):
            if not isinstance(s, dict):
                continue
            if not s.get("subnet") or not s.get("mask"):
                errs.append(f"IPv4 子网[{si}]：subnet/mask 不能为空。")
                nets.append((si, None))
            else:
                try:
                    nets.append((si, ipaddress.IPv4Network(f"{s.get('subnet')}/{s.get('mask')}", strict=False)))
                except Exception:
                    nets.append((si, None))
                    errs.append(f"IPv4 子网[{si}]：subnet/mask 解析失败（{s.get('subnet')}/{s.get('mask')}）。")
            for nd in s.get("netDeviceIds", []) or []:
                k = netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1))
                if k not in all_nd:
                    errs.append(f"IPv4 子网[{si}]：引用不存在的 netDeviceId（{nd_label(k)}）。")
                if k in used:
                    errs.append(f"IPv4：同一 netDevice 不能分配到多个子网或同时 fixed/auto（{nd_label(k)}）。")
                used.add(k)
            for fx in s.get("fixed", []) or []:
                nd = (fx or {}).get("netDeviceId", {})
                k = netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1))
                if k not in all_nd:
                    errs.append(f"IPv4 子网[{si}]：fixed 引用不存在的 netDeviceId（{nd_label(k)}）。")
                if k in used:
                    errs.append(f"IPv4：同一 netDevice 不能分配到多个子网或同时 fixed/auto（{nd_label(k)}）。")
                used.add(k)

        # 子网重复 / 冲突（重叠）检查
        valid_nets = [(i, n) for i, n in nets if n is not None]
        seen_exact: Set[Tuple[str, int]] = set()
        for i, n in valid_nets:
            sig = (str(n.network_address), int(n.prefixlen))
            if sig in seen_exact:
                errs.append(f"IPv4 子网[{i}]：不允许与其它子网完全相同（{n.with_prefixlen}）。")
            seen_exact.add(sig)
        for a in range(len(valid_nets)):
            ia, na = valid_nets[a]
            for b in range(a + 1, len(valid_nets)):
                ib, nb = valid_nets[b]
                if na.overlaps(nb):
                    if na.network_address == nb.network_address and na.prefixlen == nb.prefixlen:
                        continue
                    errs.append(f"IPv4 子网[{ia}] 与 子网[{ib}] 地址空间冲突（{na.with_prefixlen} ↔ {nb.with_prefixlen}）。")

    elif key == "ipv6Network":
        all_nd = set(all_netdevices_from_links(data))
        used: Set[str] = set()
        nets6: List[Tuple[int, Optional[ipaddress.IPv6Network]]] = []
        for si, s in enumerate(data.get("ipv6Network", []) or []):
            if not isinstance(s, dict):
                continue
            if not s.get("subnet"):
                errs.append(f"IPv6 子网[{si}]：subnet 不能为空。")
                nets6.append((si, None))
            else:
                try:
                    pl = int(s.get("prefixLength", 64))
                    nets6.append((si, ipaddress.IPv6Network(f"{s.get('subnet')}/{pl}", strict=False)))
                except Exception:
                    nets6.append((si, None))
                    errs.append(f"IPv6 子网[{si}]：subnet/prefixLength 解析失败（{s.get('subnet')}/{s.get('prefixLength', 64)}）。")
            for nd in s.get("netDeviceIds", []) or []:
                k = netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1))
                if k not in all_nd:
                    errs.append(f"IPv6 子网[{si}]：引用不存在的 netDeviceId（{nd_label(k)}）。")
                if k in used:
                    errs.append(f"IPv6：同一 netDevice 不能分配到多个子网或同时 fixed/auto（{nd_label(k)}）。")
                used.add(k)
            for fx in s.get("fixed", []) or []:
                nd = (fx or {}).get("netDeviceId", {})
                k = netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1))
                if k not in all_nd:
                    errs.append(f"IPv6 子网[{si}]：fixed 引用不存在的 netDeviceId（{nd_label(k)}）。")
                if k in used:
                    errs.append(f"IPv6：同一 netDevice 不能分配到多个子网或同时 fixed/auto（{nd_label(k)}）。")
                used.add(k)

        # 子网重复 / 冲突（重叠）检查
        valid_nets6 = [(i, n) for i, n in nets6 if n is not None]
        seen_exact6: Set[Tuple[str, int]] = set()
        for i, n in valid_nets6:
            sig = (str(n.network_address), int(n.prefixlen))
            if sig in seen_exact6:
                errs.append(f"IPv6 子网[{i}]：不允许与其它子网完全相同（{n.with_prefixlen}）。")
            seen_exact6.add(sig)
        for a in range(len(valid_nets6)):
            ia, na = valid_nets6[a]
            for b in range(a + 1, len(valid_nets6)):
                ib, nb = valid_nets6[b]
                if na.overlaps(nb):
                    if na.network_address == nb.network_address and na.prefixlen == nb.prefixlen:
                        continue
                    errs.append(f"IPv6 子网[{ia}] 与 子网[{ib}] 地址空间冲突（{na.with_prefixlen} ↔ {nb.with_prefixlen}）。")

    elif key in ("ipv4RoutingProtocol", "ipv6RoutingProtocol"):
        if data.get("internet", {}).get("enableGlobalRouting", False):
            return []
        entries = data.get(key, []) or []
        seen_nid: Set[int] = set()
        for it in entries:
            if not isinstance(it, dict):
                continue
            nid = it.get("nodeId")
            if isinstance(nid, int):
                if nid in seen_nid:
                    errs.append(f"{key}：nodeId {nid} 不能重复。")
                seen_nid.add(nid)
            if nid not in nset:
                errs.append(f"{key}：nodeId {nid} 不存在于 Nodes。")

            # 同节点内协议 type 不允许重复
            list_key = "ipv4RoutingList" if key == "ipv4RoutingProtocol" else "ipv6RoutingList"
            lst = it.get(list_key, []) or []
            if isinstance(lst, list):
                seen = set()
                for p in lst:
                    if not isinstance(p, dict):
                        continue
                    t = str(p.get("type", "")).strip()
                    if not t:
                        continue
                    if t in seen:
                        errs.append(f"{key}：nodeId {nid} 的路由协议 type 不能重复（{t}）。")
                        break
                    seen.add(t)

    elif key == "mobility":
        entries = data.get("mobility", []) or []
        seen_nid: Set[int] = set()
        for i, it in enumerate(entries):
            if not isinstance(it, dict):
                continue
            nid = it.get("nodeId")
            if not isinstance(nid, int):
                continue
            if nid in seen_nid:
                errs.append(f"mobility：nodeId {nid} 不能重复（条目索引 {i}）。")
            seen_nid.add(nid)
            if nid not in nset:
                errs.append(f"mobility：nodeId {nid} 不存在于 Nodes。")

    elif key == "applications":
        entries = data.get("applications", []) or []
        seen_pairs: Set[Tuple[int, int]] = set()

        # load schema once (for required-only check)
        uni = None
        items_sch = None
        try:
            schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
            uni = load_unified_schema(schema_path)
            apps_sch = stage_schema(uni, "applications")
            items_sch = (apps_sch.get("items", {}) if isinstance(apps_sch, dict) else {})
        except Exception:
            uni = None
            items_sch = None

        for idx, it in enumerate(entries):
            if not isinstance(it, dict):
                continue
            nid = it.get("nodeId")
            if nid not in nset:
                errs.append(f"applications：nodeId {nid} 不存在于 Nodes。")

            app_id = it.get("applicationId")
            if not isinstance(nid, int) or not isinstance(app_id, int):
                continue

            pair = (nid, app_id)
            if pair in seen_pairs:
                errs.append(f"applications：nodeId={nid} 的 applicationId={app_id} 不能重复（条目索引 {idx}）。")
            seen_pairs.add(pair)

            # required-only validation by schema oneOf(type)
            try:
                if isinstance(items_sch, dict):
                    picked = _schema_pick_oneof(items_sch.get("oneOf", []) or [], {"type": str(it.get("type", ""))})
                    errs.extend(schema_required_errors(it, picked, ["applications", idx]))
            except Exception:
                pass

    elif key == "simulator":
        sim = data.get("simulator", {}) or {}
        if not sim.get("simName"):
            errs.append("simName 不能为空。")
        if not sim.get("duration"):
            errs.append("duration 不能为空。")

    # ===== schema required validation (stage-level) =====
    try:
        schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
        sch = load_unified_schema(schema_path)
        stg = stage_schema(sch, key)
        if stg:
            # prefix errors with stage key for定位
            errs.extend(schema_required_errors(data.get(key), stg, [key]))
    except Exception:
        # ignore schema issues; keep existing custom checks
        pass

    return errs


# ---------------------------
# Defaults for links
# ---------------------------
def default_wifi_link(link_id: int) -> Dict[str, Any]:
    return {
        "linkId": link_id,
        "type": "wifi",
        "wifiStandard": "WIFI_STANDARD_80211a",
        "errorRateModel": "ns3::YansErrorRateModel",
        "wifiManager": {
            "type": "ns3::ConstantRateWifiManager",
            "dataMode": "OfdmRate6Mbps",
            "controlMode": "OfdmRate6Mbps",
        },
        "channel": {
            "type": "ns3::YansWifiChannel",
            "propagationDelay": "ns3::ConstantSpeedPropagationDelayModel",
            "propagationLoss": [{"type": "ns3::FriisPropagationLossModel"}],
        },
        "netDevices": [],
    }


def default_p2p_link(link_id: int) -> Dict[str, Any]:
    return {
        "linkId": link_id,
        "type": "p2p",
        "device": {"dataRate": "10Mbps", "mtu": 1500},
        "channel": {"delay": "2ms"},
        "queue": {"type": "ns3::DropTailQueue"},
        "netDevices": [],
    }


def default_csma_link(link_id: int) -> Dict[str, Any]:
    return {
        "linkId": link_id,
        "type": "csma",
        "channel": {"dataRate": "100Mbps", "delay": "6560ns"},
        "device": {"mtu": 1500},
        "queue": {"type": "ns3::DropTailQueue"},
        "netDevices": [],
    }


def default_netdevice_for_link(link_type: str, nid: int, link_id: int) -> Dict[str, Any]:
    if link_type == "wifi":
        return {
            "nodeId": nid,
            "wifiMac": {"type": "ns3::AdhocWifiMac", "ssid": f"ssid{link_id}"},
            "wifiPhy": {
                "channelSettings": "{48, 20, BAND_5GHZ, 0}",
                "txPowerStart": 20.0,
                "txPowerEnd": 20.0,
                "rxSensitivity": -92.0,
                "ccaEdThreshold": -62.0,
            },
        }
    return {"nodeId": nid}


def reset_link_to_type(existing_link: Dict[str, Any], new_type: str) -> Dict[str, Any]:
    lid = int(existing_link.get("linkId", 0))
    if new_type == "wifi":
        return default_wifi_link(lid)
    if new_type == "p2p":
        return default_p2p_link(lid)
    return default_csma_link(lid)


# ---------------------------
# Render stages
# ---------------------------
def render_header(stage_name: str, idx: int):
    st.markdown(f"### {stage_name}")
    st.caption(f"进度：{idx+1} / {len(STAGES)}")




def node_reference_reasons(data: Dict[str, Any], node_id: int) -> List[str]:
    """Return human-readable reasons why nodeId is still referenced in later stages."""
    nid = int(node_id)
    reasons: List[str] = []

    # links.netDevices
    for link in (data.get("links", []) or []):
        if not isinstance(link, dict):
            continue
        lid = link.get("linkId")
        for nd in (link.get("netDevices", []) or []):
            if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                reasons.append(f"links.linkId={lid} 的 netDevices")
                break

    # ipv4Network / ipv6Network netDeviceIds + fixed
    for s in (data.get("ipv4Network", []) or []):
        if not isinstance(s, dict):
            continue
        name = f"ipv4Network({s.get('subnet','?')}/{s.get('mask','?')})"
        for nd in (s.get("netDeviceIds", []) or []):
            if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                reasons.append(f"{name}.netDeviceIds")
                break
        for fx in (s.get("fixed", []) or []):
            nd = (fx or {}).get("netDeviceId", {}) if isinstance(fx, dict) else {}
            if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                reasons.append(f"{name}.fixed")
                break

    for s in (data.get("ipv6Network", []) or []):
        if not isinstance(s, dict):
            continue
        name = f"ipv6Network({s.get('subnet','?')}/{s.get('prefixLength',64)})"
        for nd in (s.get("netDeviceIds", []) or []):
            if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                reasons.append(f"{name}.netDeviceIds")
                break
        for fx in (s.get("fixed", []) or []):
            nd = (fx or {}).get("netDeviceId", {}) if isinstance(fx, dict) else {}
            if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
                reasons.append(f"{name}.fixed")
                break

    # routing
    for it in (data.get("ipv4RoutingProtocol", []) or []):
        if isinstance(it, dict) and int(it.get("nodeId", -1)) == nid:
            reasons.append("ipv4RoutingProtocol")
            break
    for it in (data.get("ipv6RoutingProtocol", []) or []):
        if isinstance(it, dict) and int(it.get("nodeId", -1)) == nid:
            reasons.append("ipv6RoutingProtocol")
            break

    # mobility
    for it in (data.get("mobility", []) or []):
        if isinstance(it, dict) and int(it.get("nodeId", -1)) == nid:
            reasons.append("mobility")
            break

    # applications: app.nodeId or socket.netDeviceId.nodeId
    for it in (data.get("applications", []) or []):
        if not isinstance(it, dict):
            continue
        if int(it.get("nodeId", -1)) == nid:
            reasons.append("applications.nodeId")
            break
        sock = it.get("socket", {}) if isinstance(it.get("socket"), dict) else {}
        nd = sock.get("netDeviceId", {}) if isinstance(sock.get("netDeviceId"), dict) else {}
        if isinstance(nd, dict) and int(nd.get("nodeId", -1)) == nid:
            reasons.append("applications.socket.netDeviceId")
            break

    # de-dup
    return sorted(set(reasons))


def link_reference_reasons(data: Dict[str, Any], link_id: int) -> List[str]:
    """Return human-readable reasons why linkId is still referenced in later stages."""
    lid = int(link_id)
    reasons: List[str] = []

    # ipv4Network / ipv6Network netDeviceIds + fixed
    for s in (data.get("ipv4Network", []) or []):
        if not isinstance(s, dict):
            continue
        name = f"ipv4Network({s.get('subnet','?')}/{s.get('mask','?')})"
        for nd in (s.get("netDeviceIds", []) or []):
            if isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid:
                reasons.append(f"{name}.netDeviceIds")
                break
        for fx in (s.get("fixed", []) or []):
            nd = (fx or {}).get("netDeviceId", {}) if isinstance(fx, dict) else {}
            if isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid:
                reasons.append(f"{name}.fixed")
                break

    for s in (data.get("ipv6Network", []) or []):
        if not isinstance(s, dict):
            continue
        name = f"ipv6Network({s.get('subnet','?')}/{s.get('prefixLength',64)})"
        for nd in (s.get("netDeviceIds", []) or []):
            if isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid:
                reasons.append(f"{name}.netDeviceIds")
                break
        for fx in (s.get("fixed", []) or []):
            nd = (fx or {}).get("netDeviceId", {}) if isinstance(fx, dict) else {}
            if isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid:
                reasons.append(f"{name}.fixed")
                break

    # applications.socket.netDeviceId.linkId
    for it in (data.get("applications", []) or []):
        if not isinstance(it, dict):
            continue
        sock = it.get("socket", {}) if isinstance(it.get("socket"), dict) else {}
        nd = sock.get("netDeviceId", {}) if isinstance(sock.get("netDeviceId"), dict) else {}
        if isinstance(nd, dict) and int(nd.get("linkId", -1)) == lid:
            reasons.append("applications.socket.netDeviceId")
            break

    return sorted(set(reasons))

def render_nodes(data: Dict[str, Any]):
    nodes = data.get("nodes", [])
    if not isinstance(nodes, list):
        nodes = []

    nodes.sort(key=lambda x: x.get("nodeId", 0) if isinstance(x, dict) else 0)
    data["nodes"] = nodes

    st.caption("节点列表（只需要 nodeId + role）")
    roles = ["gateway", "router", "switch", "terminal", "adhoc"]

    for i, n in enumerate(nodes):
        if not isinstance(n, dict):
            continue
        box = st.container(border=True)
        with box:
            c1, c2, c3 = st.columns([1.4, 2.2, 1])
            with c1:
                n["nodeId"] = int(
                    st.number_input(
                        "nodeId",
                        min_value=0,
                        step=1,
                        value=int(n.get("nodeId", 0)),
                        key=f"nodes.nodeId.{i}",
                    )
                )
            with c2:
                cur = n.get("role", "router")
                if cur not in roles:
                    cur = "router"
                n["role"] = st.selectbox("role", roles, index=roles.index(cur), key=f"nodes.role.{i}")
            with c3:
                if st.button("删除", key=f"nodes.del.{i}", use_container_width=True):
                    nid = int(nodes[i].get("nodeId", -1)) if isinstance(nodes[i], dict) else -1
                    reasons = node_reference_reasons(st.session_state.data, nid) if nid >= 0 else []
                    if reasons:
                        st.error(f"无法删除 nodeId={nid}：已被后续步骤引用（{', '.join(reasons)}）。请先到后续步骤解除绑定。")
                    else:
                        nodes.pop(i)
                        st.rerun()

    row = st.columns([1.4, 3])
    if row[0].button("新增节点", key="nodes.add", use_container_width=True):
        nodes.append({"nodeId": (max([x.get("nodeId", -1) for x in nodes] + [-1]) + 1), "role": "router"})
        st.rerun()

    with row[1].expander("快速生成", expanded=False):
        n = st.number_input("数量", min_value=1, step=1, value=5, key="nodes.gen.n")
        role = st.selectbox("默认 role", roles, index=roles.index("router"), key="nodes.gen.role")
        if st.button("生成", key="nodes.gen.go", use_container_width=True):
            start = max([x.get("nodeId", -1) for x in nodes] + [-1]) + 1
            for k in range(int(n)):
                nodes.append({"nodeId": start + k, "role": role})
            st.rerun()

    ids = [n.get("nodeId") for n in nodes if isinstance(n, dict)]
    if len(ids) != len(set(ids)):
        st.error("nodeId 有重复，请修正。")



def render_links(data: Dict[str, Any]):
    links = data.get("links", [])
    if not isinstance(links, list):
        links = []
    data["links"] = links

    # 新增区域：尽量单行
    bar = st.container(border=True)
    with bar:
        c1, c2 = st.columns([4.0, 1.2])
        new_type = c1.selectbox("新增 link 的 type", ["wifi", "p2p", "csma"], index=0, key="links.new.type")
        if c2.button("新增", key="links.add", use_container_width=True):
            lid = new_id(links, "linkId")
            links.append(reset_link_to_type({"linkId": lid}, new_type))
            st.rerun()

    order = sorted(range(len(links)), key=lambda i: links[i].get("linkId", 0) if isinstance(links[i], dict) else 0)

    st.markdown("#### 链路列表")
    if len(order) == 0:
        st.info("暂无 link：请先新增。")

    for i in order:
        link = links[i]
        if not isinstance(link, dict):
            continue

        link_id = link.get("linkId", "?")
        link_type = link.get("type", "?")
        nds = link.get("netDevices", []) or []
        nd_count = len(nds) if isinstance(nds, list) else 0

        card = st.container(border=True)
        with card:
            # 一行：基础信息 + 按钮（避免重叠/换行）
            c0, c1, c2, c3, c4, c5 = st.columns([1.2, 1.4, 2.2, 1.1, 1.1, 1.1])
            c0.markdown(f"linkId：**{link_id}**")
            c1.markdown(f"type：**{link_type}**")
            c2.markdown(f"netDevices：**{nd_count}**")

            if c3.button("编辑", key=f"link.edit.{i}", use_container_width=True):
                st.session_state.open_link_dialog = True
                st.session_state.edit_link_id = int(link.get("linkId", -1))
                st.rerun()

            if c4.button("复制", key=f"link.copy.{i}", use_container_width=True):
                it = copy.deepcopy(link)
                it["linkId"] = new_id(links, "linkId")
                links.append(it)
                st.rerun()

            if c5.button("删除", key=f"link.del.{i}", use_container_width=True):
                lid = int(links[i].get("linkId", -1)) if isinstance(links[i], dict) else -1
                reasons = link_reference_reasons(st.session_state.data, lid) if lid >= 0 else []
                if reasons:
                    st.error(f"无法删除 linkId={lid}：已被后续步骤引用（{', '.join(reasons)}）。请先到后续步骤解除绑定。")
                else:
                    links.pop(i)
                    st.session_state.open_link_dialog = False
                    st.session_state.edit_link_id = None
                    st.rerun()

    # dialog editor
    if st.session_state.get("open_link_dialog") and st.session_state.get("edit_link_id") is not None:
        edit_id = int(st.session_state.edit_link_id)
        idx = None
        for j, lk in enumerate(links):
            if isinstance(lk, dict) and int(lk.get("linkId", -2)) == edit_id:
                idx = j
                break

        if idx is not None:
            link = links[idx]

            @st.dialog(f"编辑 link（linkId {link.get('linkId')}）")
            def link_dialog():
                nonlocal links, link, idx

                # base
                c1, c2 = st.columns([1, 2])
                with c1:
                    link["linkId"] = int(
                        st.number_input(
                            "linkId",
                            min_value=0,
                            step=1,
                            value=int(link.get("linkId", 0)),
                            key=f"dlg.link.{idx}.id",
                        )
                    )
                with c2:
                    t0 = link.get("type", "wifi")
                    t1 = st.selectbox(
                        "type",
                        ["wifi", "p2p", "csma"],
                        index=["wifi", "p2p", "csma"].index(t0) if t0 in ("wifi", "p2p", "csma") else 0,
                        key=f"dlg.link.{idx}.type",
                    )
                    if t1 != t0:
                        link = reset_link_to_type(link, t1)

                st.divider()

                # netDevices
                st.markdown("**netDevices**")
                nds = link.get("netDevices", []) or []
                if not isinstance(nds, list):
                    nds = []
                nds.sort(key=lambda x: x.get("nodeId", 0) if isinstance(x, dict) else 0)

                nids = node_ids(st.session_state.data)
                used_nodes = {nd.get("nodeId") for nd in nds if isinstance(nd, dict) and isinstance(nd.get("nodeId"), int)}
                avail_nodes = [x for x in nids if x not in used_nodes]

                add_row = st.container(border=True)
                with add_row:
                    a1, a2, a3 = st.columns([2.6, 1.2, 1.2])
                    with a1:
                        sel = st.selectbox(
                            "新增 nodeId",
                            options=[None] + avail_nodes,
                            format_func=lambda x: "(选择)" if x is None else str(x),
                            key=f"dlg.link.{idx}.nd.add.sel",
                        )
                    with a2:
                        if st.button("新增", key=f"dlg.link.{idx}.nd.add", disabled=(sel is None), use_container_width=True):
                            nds.append(default_netdevice_for_link(link.get("type", "wifi"), int(sel), int(link.get("linkId", 0))))
                            link["netDevices"] = nds
                            st.rerun()
                    with a3:
                        if st.button("全部加入", key=f"dlg.link.{idx}.nd.addall", disabled=(len(avail_nodes) == 0), use_container_width=True):
                            for nid in avail_nodes:
                                nds.append(default_netdevice_for_link(link.get("type", "wifi"), int(nid), int(link.get("linkId", 0))))
                            link["netDevices"] = nds
                            st.rerun()

                if len(nds) == 0:
                    st.info("暂无 netDevice：请先新增。")

                # netDevice cards（仅显示 nodeId + 按钮，不显示其它属性）
                for j, nd in enumerate(nds):
                    if not isinstance(nd, dict):
                        continue

                    nd_card = st.container(border=True)
                    with nd_card:
                        h0, h1, h2, h3 = st.columns([3.2, 1.2, 1.2, 1.2])
                        h0.markdown(f"nodeId：**{nd.get('nodeId')}**")

                        open_key = f"dlg.link.{idx}.nd.open.{j}"
                        if open_key not in st.session_state:
                            st.session_state[open_key] = False

                        copy_key = f"dlg.link.{idx}.nd.copy.{j}"
                        if copy_key not in st.session_state:
                            st.session_state[copy_key] = False

                        if h1.button("编辑", key=f"dlg.link.{idx}.nd.editbtn.{j}", use_container_width=True):
                            st.session_state[open_key] = True
                            st.session_state[copy_key] = False
                            st.rerun()

                        if h2.button("复制", key=f"dlg.link.{idx}.nd.copybtn.{j}", use_container_width=True, disabled=(len(avail_nodes) == 0)):
                            st.session_state[copy_key] = True
                            st.session_state[open_key] = False
                            st.rerun()

                        if h3.button("删除", key=f"dlg.link.{idx}.nd.del.{j}", use_container_width=True):
                            nd_node = int(nds[j].get("nodeId", -1)) if isinstance(nds[j], dict) else -1
                            nds.pop(j)
                            if nd_node >= 0:
                                cascade_remove_netdevice(st.session_state.data, int(link.get("linkId", -1)), nd_node)
                            link["netDevices"] = nds
                            st.rerun()

                        if st.session_state.get(copy_key):
                            box = st.container(border=True)
                            with box:
                                t1, t2 = st.columns([3, 1])
                                tgt = t1.selectbox(
                                    "复制到 nodeId",
                                    options=[None] + avail_nodes,
                                    format_func=lambda x: "(选择)" if x is None else str(x),
                                    key=f"dlg.link.{idx}.nd.copy.tgt.{j}",
                                )
                                if t2.button("确认", key=f"dlg.link.{idx}.nd.copy.go.{j}", disabled=(tgt is None), use_container_width=True):
                                    it = copy.deepcopy(nd)
                                    it["nodeId"] = int(tgt)
                                    nds.append(it)
                                    link["netDevices"] = nds
                                    st.session_state[copy_key] = False
                                    st.rerun()
                                if st.button("取消", key=f"dlg.link.{idx}.nd.copy.cancel.{j}"):
                                    st.session_state[copy_key] = False
                                    st.rerun()

                        if st.session_state.get(open_key):
                            edit_box = st.container(border=True)
                            with edit_box:
                                if link.get("type") == "wifi":
                                    mac = nd.get("wifiMac", {}) if isinstance(nd.get("wifiMac"), dict) else {}
                                    phy = nd.get("wifiPhy", {}) if isinstance(nd.get("wifiPhy"), dict) else {}
                                    cA, cB = st.columns(2)
                                    with cA:
                                        mac_type_in = st.text_input(
                                            "wifiMac.type",
                                            value=str(mac.get("type", "ns3::AdhocWifiMac")),
                                            key=f"dlg.link.{idx}.nd.{j}.mac.type",
                                        )
                                        mac["type"] = ensure_ns3_type_name(mac_type_in)
                                        mac["ssid"] = st.text_input(
                                            "wifiMac.ssid",
                                            value=str(mac.get("ssid", f"ssid{int(link.get('linkId',0))}")),
                                            key=f"dlg.link.{idx}.nd.{j}.mac.ssid",
                                        )
                                    with cB:
                                        # wifiPhy.* 全部为可选字段（按 schema）
                                        cs_val = st.text_input(
                                            "wifiPhy.channelSettings（可选）",
                                            value=str(phy.get("channelSettings", "")),
                                            placeholder="例如：{48, 20, BAND_5GHZ, 0}",
                                            key=f"dlg.link.{idx}.nd.{j}.phy.cs",
                                        )
                                        if str(cs_val).strip() == "":
                                            phy.pop("channelSettings", None)
                                        else:
                                            phy["channelSettings"] = str(cs_val)

                                        phy["txPowerStart"] = float(
                                            st.number_input(
                                                "wifiPhy.txPowerStart（可选）",
                                                value=float(phy.get("txPowerStart", 20.0)),
                                                key=f"dlg.link.{idx}.nd.{j}.phy.tps",
                                            )
                                        )
                                        phy["txPowerEnd"] = float(
                                            st.number_input(
                                                "wifiPhy.txPowerEnd（可选）",
                                                value=float(phy.get("txPowerEnd", 20.0)),
                                                key=f"dlg.link.{idx}.nd.{j}.phy.tpe",
                                            )
                                        )
                                        phy["rxSensitivity"] = float(
                                            st.number_input(
                                                "wifiPhy.rxSensitivity（可选）",
                                                value=float(phy.get("rxSensitivity", -92.0)),
                                                key=f"dlg.link.{idx}.nd.{j}.phy.rxs",
                                            )
                                        )
                                        phy["ccaEdThreshold"] = float(
                                            st.number_input(
                                                "wifiPhy.ccaEdThreshold（可选）",
                                                value=float(phy.get("ccaEdThreshold", -62.0)),
                                                key=f"dlg.link.{idx}.nd.{j}.phy.cca",
                                            )
                                        )
                                    nd["wifiMac"] = mac
                                    nd["wifiPhy"] = phy
                                else:
                                    st.caption("该类型 netDevice 暂无额外字段（可后续扩展）。")

                                b1, b2 = st.columns([1, 1])
                                if b1.button("关闭", key=f"dlg.link.{idx}.nd.close.{j}", use_container_width=True):
                                    st.session_state[open_key] = False
                                    st.rerun()

                                # per-netDevice required validation (schema)
                                nd_err_key = f"dlg.link.{idx}.nd.err.{j}"
                                prev_errs = st.session_state.get(nd_err_key) or []
                                if isinstance(prev_errs, list) and len(prev_errs) > 0:
                                    st.error("必填项未完成：")
                                    for e in prev_errs[:20]:
                                        st.write(f"- {e}")
                                    if len(prev_errs) > 20:
                                        st.write(f"- ... 还有 {len(prev_errs)-20} 条")

                                if b2.button("保存并关闭", key=f"dlg.link.{idx}.nd.saveclose.{j}", use_container_width=True):
                                    try:
                                        schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
                                        uni = load_unified_schema(schema_path)
                                        links_sch = stage_schema(uni, "links")
                                        items_sch = links_sch.get("items", {}) if isinstance(links_sch.get("items"), dict) else {}
                                        lt = str(link.get("type", ""))
                                        picked_link_sch = _schema_pick_oneof(items_sch.get("oneOf", []) or [], {"type": lt})
                                        nd_schema = (((picked_link_sch.get("properties", {}) or {}).get("netDevices", {}) or {}).get("items", {}))
                                        v_errs = schema_required_errors(nd, nd_schema, ["links", idx, "netDevices", j])
                                    except Exception:
                                        v_errs = []

                                    if v_errs:
                                        st.session_state[nd_err_key] = v_errs
                                        st.rerun()
                                    else:
                                        st.session_state.pop(nd_err_key, None)
                                        nds[j] = nd
                                        link["netDevices"] = nds
                                        st.session_state[open_key] = False
                                        st.rerun()

                    nds[j] = nd

                link["netDevices"] = nds

                st.divider()
                st.markdown("**link 其它字段**")

                if link.get("type") == "wifi":
                    cA, cB = st.columns(2)
                    with cA:
                        link["wifiStandard"] = st.selectbox(
                            "wifiStandard",
                            [
                                "WIFI_STANDARD_80211a",
                                "WIFI_STANDARD_80211b",
                                "WIFI_STANDARD_80211g",
                                "WIFI_STANDARD_80211n",
                                "WIFI_STANDARD_80211ac",
                                "WIFI_STANDARD_80211ax",
                                "WIFI_STANDARD_80211be",
                            ],
                            index=0,
                            key=f"dlg.link.{idx}.wifiStandard",
                        )
                        link["errorRateModel"] = st.text_input(
                            "errorRateModel",
                            value=str(link.get("errorRateModel", "ns3::YansErrorRateModel")),
                            key=f"dlg.link.{idx}.erm",
                        )
                    with cB:
                        wm = link.get("wifiManager", {}) if isinstance(link.get("wifiManager"), dict) else {}
                        wm["type"] = st.text_input(
                            "wifiManager.type",
                            value=str(wm.get("type", "ns3::ConstantRateWifiManager")),
                            key=f"dlg.link.{idx}.wm.type",
                        )
                        wm["dataMode"] = st.text_input(
                            "wifiManager.dataMode",
                            value=str(wm.get("dataMode", "OfdmRate6Mbps")),
                            key=f"dlg.link.{idx}.wm.dm",
                        )
                        wm["controlMode"] = st.text_input(
                            "wifiManager.controlMode",
                            value=str(wm.get("controlMode", "OfdmRate6Mbps")),
                            key=f"dlg.link.{idx}.wm.cm",
                        )
                        link["wifiManager"] = wm

                    # channel（wifi 必填）
                    st.markdown("**channel**")
                    ch = link.get("channel", {}) if isinstance(link.get("channel"), dict) else {}
                    cC, cD = st.columns(2)
                    with cC:
                        ch_type_opts = [
                            "ns3::YansWifiChannel",
                            "ns3::SingleModelSpectrumChannel",
                            "ns3::MultiModelSpectrumChannel",
                        ]
                        cur_ch_type = str(ch.get("type", ch_type_opts[0]))
                        try:
                            ch_type_idx = ch_type_opts.index(cur_ch_type)
                        except ValueError:
                            ch_type_idx = 0
                        ch["type"] = st.selectbox(
                            "channel.type",
                            ch_type_opts,
                            index=ch_type_idx,
                            key=f"dlg.link.{idx}.wifi.ch.type",
                        )
                        ch["propagationDelay"] = st.text_input(
                            "channel.propagationDelay",
                            value=str(ch.get("propagationDelay", "ns3::ConstantSpeedPropagationDelayModel")),
                            key=f"dlg.link.{idx}.wifi.ch.delay",
                        )
                    with cD:
                        loss_opts = [
                            "ns3::FriisPropagationLossModel",
                            "ns3::LogDistancePropagationLossModel",
                            "ns3::NakagamiPropagationLossModel",
                        ]
                        cur_losses = []
                        if isinstance(ch.get("propagationLoss"), list):
                            for it in ch.get("propagationLoss", []):
                                if isinstance(it, dict) and isinstance(it.get("type"), str):
                                    cur_losses.append(it["type"])
                        if not cur_losses:
                            cur_losses = [loss_opts[0]]
                        default_losses = [x for x in cur_losses if x in loss_opts]
                        if not default_losses:
                            default_losses = [loss_opts[0]]
                        selected_losses = st.multiselect(
                            "channel.propagationLoss（至少 1 个）",
                            loss_opts,
                            default=default_losses,
                            key=f"dlg.link.{idx}.wifi.ch.loss",
                        )
                        if not selected_losses:
                            selected_losses = [loss_opts[0]]
                        # 只保留 type（不暴露其它参数）
                        ch["propagationLoss"] = [{"type": t} for t in selected_losses]
                    link["channel"] = ch

                elif link.get("type") == "p2p":
                    dev = link.get("device", {}) if isinstance(link.get("device"), dict) else {}
                    ch = link.get("channel", {}) if isinstance(link.get("channel"), dict) else {}
                    cA, cB = st.columns(2)
                    with cA:
                        dev["dataRate"] = st.text_input(
                            "device.dataRate（可选）", value=str(dev.get("dataRate", "10Mbps")), key=f"dlg.link.{idx}.p2p.dr"
                        )
                        dev["mtu"] = int(
                            st.number_input("device.mtu（可选）", min_value=0, step=1, value=int(dev.get("mtu", 1500)), key=f"dlg.link.{idx}.p2p.mtu")
                        )
                    with cB:
                        ch["delay"] = st.text_input("channel.delay（可选）", value=str(ch.get("delay", "2ms")), key=f"dlg.link.{idx}.p2p.delay")
                        q_type = st.text_input(
                            "queue.type（可选）",
                            value=str((link.get("queue") or {}).get("type", "ns3::DropTailQueue")) if isinstance(link.get("queue"), dict) else "ns3::DropTailQueue",
                            key=f"dlg.link.{idx}.p2p.queue.type",
                        )
                        if str(q_type).strip() == "":
                            link.pop("queue", None)
                        else:
                            link["queue"] = {"type": str(q_type).strip()}
                    link["device"] = dev
                    link["channel"] = ch

                else:
                    dev = link.get("device", {}) if isinstance(link.get("device"), dict) else {}
                    ch = link.get("channel", {}) if isinstance(link.get("channel"), dict) else {}
                    cA, cB = st.columns(2)
                    with cA:
                        ch["dataRate"] = st.text_input(
                            "channel.dataRate（可选）", value=str(ch.get("dataRate", "100Mbps")), key=f"dlg.link.{idx}.csma.dr"
                        )
                        ch["delay"] = st.text_input("channel.delay（可选）", value=str(ch.get("delay", "6560ns")), key=f"dlg.link.{idx}.csma.delay")
                    with cB:
                        dev["mtu"] = int(
                            st.number_input("device.mtu（可选）", min_value=0, step=1, value=int(dev.get("mtu", 1500)), key=f"dlg.link.{idx}.csma.mtu")
                        )
                        q_type = st.text_input(
                            "queue.type（可选）",
                            value=str((link.get("queue") or {}).get("type", "ns3::DropTailQueue")) if isinstance(link.get("queue"), dict) else "ns3::DropTailQueue",
                            key=f"dlg.link.{idx}.csma.queue.type",
                        )
                        if str(q_type).strip() == "":
                            link.pop("queue", None)
                        else:
                            link["queue"] = {"type": str(q_type).strip()}
                    link["device"] = dev
                    link["channel"] = ch

                links[idx] = link
                st.session_state.data["links"] = links

                st.divider()
                if st.button("关闭", key=f"dlg.link.{idx}.close", use_container_width=True):
                    st.session_state.open_link_dialog = False
                    st.session_state.edit_link_id = None
                    st.rerun()

            link_dialog()

def render_internet(data: Dict[str, Any]):
    inet = data.get("internet", {})
    if not isinstance(inet, dict):
        inet = default_internet_stack()

    # 确保 4 个子对象存在
    for k in ("ipv4", "ipv6", "tcp", "udp"):
        if k not in inet or not isinstance(inet.get(k), dict):
            inet[k] = default_internet_stack()[k]

    inet["enableGlobalRouting"] = bool(st.checkbox("enableGlobalRouting", value=bool(inet.get("enableGlobalRouting", False))))

    st.caption("说明：InternetStack 默认安装；启用 enableGlobalRouting 后，IPv4/IPv6 路由页面会自动跳过，并导出空 routing 列表。")
    data["internet"] = inet
    if inet["enableGlobalRouting"]:
        data["ipv4RoutingProtocol"] = []
        data["ipv6RoutingProtocol"] = []

    spacer(0.20)
    st.markdown("#### 协议参数")

    cards = st.columns(2)
    blocks = [
        ("ipv4", "IPv4"),
        ("ipv6", "IPv6"),
        ("tcp", "TCP"),
        ("udp", "UDP"),
    ]

    for idx2, (k, title) in enumerate(blocks):
        col = cards[idx2 % 2]
        with col:
            box = st.container(border=True)
            with box:
                a1, a2 = st.columns([3.0, 1.2])
                a1.markdown(f"**{title}**")
                if a2.button("编辑", key=f"inet.edit.{k}", use_container_width=True):
                    st.session_state.open_inet_dialog = True
                    st.session_state.edit_inet_kind = k
                    st.rerun()

    if st.session_state.get("open_inet_dialog") and st.session_state.get("edit_inet_kind") in ("ipv4", "ipv6", "tcp", "udp"):
        kind = st.session_state.edit_inet_kind
        title = {"ipv4": "IPv4", "ipv6": "IPv6", "tcp": "TCP", "udp": "UDP"}[kind]

        @st.dialog(f"编辑 Internet 栈参数（{title}）")
        def inet_dialog():
            nonlocal inet, kind

            obj = inet.get(kind, {}) if isinstance(inet.get(kind), dict) else {}
            defaults = default_internet_stack()[kind]

            # schema for optional/required marks
            schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
            uni = load_unified_schema(schema_path)
            inet_sch = stage_schema(uni, "internet")
            kind_schema = ((inet_sch.get("properties", {}) or {}).get(kind, {})) if isinstance(inet_sch, dict) else {}

            # 统一使用两列布局
            def bool_input(name: str):
                lbl = opt_label(name, kind_schema, name)
                obj[name] = bool(st.checkbox(lbl, value=bool(obj.get(name, defaults.get(name, False))), key=f"dlg.inet.{kind}.{name}"))
            def int_input(name: str):
                lbl = opt_label(name, kind_schema, name)
                obj[name] = int(st.number_input(lbl, step=1, value=int(obj.get(name, defaults.get(name, 0))), key=f"dlg.inet.{kind}.{name}"))
            def str_input(name: str):
                lbl = opt_label(name, kind_schema, name)
                obj[name] = st.text_input(lbl, value=str(obj.get(name, defaults.get(name, ""))), key=f"dlg.inet.{kind}.{name}")

            if kind in ("ipv4", "ipv6"):
                c1, c2 = st.columns(2)
                with c1:
                    int_input("defaultTtl")
                    bool_input("ipForward")
                    bool_input("enableMtuDiscovery")
                    str_input("fragmentExpirationTimeout")
                with c2:
                    str_input("mtuDiscoverTimeout")
                    str_input("routeCacheTimeout")
                    bool_input("enableChecksum")
                    if kind == "ipv4":
                        bool_input("weakEsModel")
                        bool_input("sendIcmpRedirect")
                    else:
                        bool_input("sendIcmpv6Redirect")
                        bool_input("disableIcmpv6")
                        bool_input("enableNdCache")

            elif kind == "tcp":
                c1, c2 = st.columns(2)
                with c1:
                    int_input("sendBufferSize")
                    int_input("receiveBufferSize")
                    str_input("variant")
                    int_input("initialCwnd")
                    int_input("segmentSize")
                    str_input("retransmitTimeout")
                with c2:
                    int_input("maxCwnd")
                    int_input("slowStartThreshold")
                    bool_input("enableSack")
                    bool_input("enableDelayedAck")
                    bool_input("enableNagle")
                    bool_input("enableKeepAlive")

            else:  # udp
                c1, c2 = st.columns(2)
                with c1:
                    int_input("sendBufferSize")
                    int_input("receiveBufferSize")
                    int_input("packetSize")
                    str_input("dataRate")
                with c2:
                    bool_input("enableChecksum")
                    bool_input("enableBroadcast")
                    bool_input("enableMulticast")

            inet[kind] = obj
            st.session_state.data["internet"] = inet

            st.divider()
            if st.button("关闭", key=f"dlg.inet.{kind}.close", use_container_width=True):
                st.session_state.open_inet_dialog = False
                st.session_state.edit_inet_kind = None
                st.rerun()

        inet_dialog()



def render_ipv4_network(data: Dict[str, Any]):
    subnets = data.get("ipv4Network", [])
    if not isinstance(subnets, list):
        subnets = []
    data["ipv4Network"] = subnets

    head = st.container(border=True)
    with head:
        c1, c2 = st.columns([1.2, 8])
        if c1.button("新增", key="ipv4.add", use_container_width=True):
            subnets.append({"subnet": "10.0.0.0", "mask": "255.255.255.0", "base": "0.0.0.1", "netDeviceIds": [], "fixed": []})
            st.rerun()
        c2.markdown("<div class='smallHint'>IPv4 子网列表：点击“编辑”进入弹窗；固定/自动分配分别对应 fixed / netDeviceIds。</div>", unsafe_allow_html=True)

    st.markdown("#### 子网列表")
    if len(subnets) == 0:
        st.info("暂无 IPv4 子网：请先新增。")

    for i, s in enumerate(list(subnets)):
        if not isinstance(s, dict):
            continue
        subnet = str(s.get("subnet", "?"))
        mask = str(s.get("mask", "?"))

        card = st.container(border=True)
        with card:
            c0, c1, c2, c3 = st.columns([5.6, 1.2, 1.2, 1.2])
            nd_num = len(s.get("netDeviceIds", []) or []) + len(s.get("fixed", []) or [])
            c0.markdown(f"subnet：**{subnet} / {mask}**  ·  netdeviceNumber：**{nd_num}**")

            if c1.button("编辑", key=f"ipv4.edit.{i}", use_container_width=True):
                st.session_state.open_ipv4_dialog = True
                st.session_state.edit_ipv4_index = i
                st.rerun()
            if c2.button("复制", key=f"ipv4.copy.{i}", use_container_width=True):
                subnets.append(copy.deepcopy(s))
                st.rerun()
            if c3.button("删除", key=f"ipv4.del.{i}", use_container_width=True):
                subnets.pop(i)
                st.session_state.open_ipv4_dialog = False
                st.session_state.edit_ipv4_index = None
                st.rerun()

    if st.session_state.get("open_ipv4_dialog") and st.session_state.get("edit_ipv4_index") is not None:
        idx = int(st.session_state.edit_ipv4_index)
        if 0 <= idx < len(subnets):
            s = subnets[idx]

            @st.dialog(f"编辑 IPv4 子网（{s.get('subnet', '')}）")
            def ipv4_dialog():
                nonlocal subnets, s, idx

                all_nd = all_netdevices_from_links(st.session_state.data)
                used_global = used_netdevices_in_ipv4(st.session_state.data)

                # 基本参数
                c1, c2, c3 = st.columns([2, 1, 1])
                with c1:
                    s["subnet"] = st.text_input("subnet", value=str(s.get("subnet", "10.0.0.0")), key=f"dlg.ipv4.{idx}.subnet")
                with c2:
                    prefix = mask_to_prefix(str(s.get("mask", "255.255.255.0"))) or 24
                    prefix = int(
                        st.selectbox(
                            "prefix",
                            [8, 16, 24, 30],
                            index=[8, 16, 24, 30].index(prefix) if prefix in (8, 16, 24, 30) else 2,
                            key=f"dlg.ipv4.{idx}.prefix",
                        )
                    )
                    s["mask"] = prefix_to_mask(prefix)
                with c3:
                    fixed_list = s.get("fixed", []) or []
                    if not isinstance(fixed_list, list):
                        fixed_list = []
                    s["base"] = compute_ipv4_base(len(fixed_list))
                    st.text_input("base", value=str(s["base"]), disabled=True, key=f"dlg.ipv4.{idx}.base")

                fixed_list = s.get("fixed", []) or []
                if not isinstance(fixed_list, list):
                    fixed_list = []
                auto_list = s.get("netDeviceIds", []) or []
                if not isinstance(auto_list, list):
                    auto_list = []

                in_this: Set[str] = set()
                for nd in auto_list:
                    if isinstance(nd, dict):
                        in_this.add(netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)))
                for fx in fixed_list:
                    nd = (fx or {}).get("netDeviceId", {})
                    if isinstance(nd, dict):
                        in_this.add(netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)))

                available = [k for k in all_nd if (k not in used_global) or (k in in_this)]
                addable = [k for k in available if k not in in_this]

                st.divider()
                st.markdown("**fixed（固定地址）**")

                r = st.columns([3, 1, 1])
                sel = r[0].selectbox(
                    "选择 netDeviceId",
                    options=[None] + addable,
                    format_func=lambda x: "(选择)" if x is None else nd_label(x),
                    key=f"dlg.ipv4.{idx}.fixed.sel",
                )
                if r[1].button("新增", key=f"dlg.ipv4.{idx}.fixed.add", disabled=(sel is None), use_container_width=True):
                    link_id, node_id = parse_netdevice_key(sel)
                    suggested = ipv4_add(f"{s['subnet']}/{s['mask']}", 1 + len(fixed_list))
                    fixed_list.append({"ipv4Address": suggested, "netDeviceId": {"nodeId": node_id, "linkId": link_id}})
                    s["fixed"] = fixed_list
                    s["base"] = compute_ipv4_base(len(fixed_list))
                    st.rerun()
                if r[2].button("全部加入", key=f"dlg.ipv4.{idx}.fixed.addall", disabled=(len(addable) == 0), use_container_width=True):
                    for k in list(addable):
                        link_id, node_id = parse_netdevice_key(k)
                        suggested = ipv4_add(f"{s['subnet']}/{s['mask']}", 1 + len(fixed_list))
                        fixed_list.append({"ipv4Address": suggested, "netDeviceId": {"nodeId": node_id, "linkId": link_id}})
                    s["fixed"] = fixed_list
                    s["base"] = compute_ipv4_base(len(fixed_list))
                    st.rerun()

                fixed_ips = set()
                for j, fx in enumerate(fixed_list):
                    nd = fx.get("netDeviceId", {}) if isinstance(fx.get("netDeviceId"), dict) else {}
                    k = netdevice_key(int(nd.get("linkId", -1)), int(nd.get("nodeId", -1)))
                    row = st.columns([2.6, 2.2, 1])
                    row[0].write(nd_label(k))
                    fx["ipv4Address"] = row[1].text_input(
                        "ipv4Address",
                        value=str(fx.get("ipv4Address", "")),
                        key=f"dlg.ipv4.{idx}.fixed.ip.{j}",
                        label_visibility="collapsed",
                    )
                    if row[2].button("删除", key=f"dlg.ipv4.{idx}.fixed.del.{j}", use_container_width=True):
                        fixed_list.pop(j)
                        s["fixed"] = fixed_list
                        s["base"] = compute_ipv4_base(len(fixed_list))
                        st.rerun()
                    fixed_ips.add(str(fx.get("ipv4Address", "")))

                st.divider()
                st.markdown("**netDeviceIds（自动分配）**")

                addable2 = [k for k in available if k not in in_this]
                r2 = st.columns([3, 1, 1])
                sel2 = r2[0].selectbox(
                    "选择 netDeviceId",
                    options=[None] + addable2,
                    format_func=lambda x: "(选择)" if x is None else nd_label(x),
                    key=f"dlg.ipv4.{idx}.auto.sel",
                )
                if r2[1].button("新增", key=f"dlg.ipv4.{idx}.auto.add", disabled=(sel2 is None), use_container_width=True):
                    link_id, node_id = parse_netdevice_key(sel2)
                    auto_list.append({"nodeId": node_id, "linkId": link_id})
                    s["netDeviceIds"] = auto_list
                    st.rerun()
                if r2[2].button("全部加入", key=f"dlg.ipv4.{idx}.auto.addall", disabled=(len(addable2) == 0), use_container_width=True):
                    for k in addable2:
                        link_id, node_id = parse_netdevice_key(k)
                        auto_list.append({"nodeId": node_id, "linkId": link_id})
                    s["netDeviceIds"] = auto_list
                    st.rerun()

                try:
                    base_offset = int(str(s["base"]).split(".")[-1])
                except Exception:
                    base_offset = len(fixed_list) + 1

                for j, nd in enumerate(auto_list):
                    k = netdevice_key(int(nd.get("linkId", -1)), int(nd.get("nodeId", -1)))
                    row = st.columns([2.6, 2.2, 1])
                    row[0].write(nd_label(k))
                    preview = ipv4_add(f"{s['subnet']}/{s['mask']}", base_offset + j)
                    row[1].caption(preview)
                    if preview and preview in fixed_ips:
                        row[1].warning("与 fixed 冲突", icon="⚠️")
                    if row[2].button("删除", key=f"dlg.ipv4.{idx}.auto.del.{j}", use_container_width=True):
                        auto_list.pop(j)
                        s["netDeviceIds"] = auto_list
                        st.rerun()

                subnets[idx] = s
                st.session_state.data["ipv4Network"] = subnets

                st.divider()
                # required validation (schema)
                err_key = f"dlg.ipv4.{idx}.errs"
                prev_errs = st.session_state.get(err_key) or []
                if isinstance(prev_errs, list) and len(prev_errs) > 0:
                    st.error("必填项未完成：")
                    for e in prev_errs[:20]:
                        st.write(f"- {e}")
                    if len(prev_errs) > 20:
                        st.write(f"- ... 还有 {len(prev_errs)-20} 条")

                if st.button("关闭", key=f"dlg.ipv4.{idx}.close", use_container_width=True):
                    try:
                        schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
                        uni = load_unified_schema(schema_path)
                        item_sch = stage_schema(uni, "ipv4Network").get("items", {})
                        v_errs = schema_required_errors(s, item_sch, ["ipv4Network", idx])
                    except Exception:
                        v_errs = []

                    if v_errs:
                        st.session_state[err_key] = v_errs
                        st.rerun()
                    else:
                        st.session_state.pop(err_key, None)
                        st.session_state.open_ipv4_dialog = False
                        st.session_state.edit_ipv4_index = None
                        st.rerun()

            ipv4_dialog()


def render_ipv6_network(data: Dict[str, Any]):
    subnets = data.get("ipv6Network", [])
    if not isinstance(subnets, list):
        subnets = []
    data["ipv6Network"] = subnets

    head = st.container(border=True)
    with head:
        c1, c2 = st.columns([1.2, 8])
        if c1.button("新增", key="ipv6.add", use_container_width=True):
            subnets.append({"subnet": "2001:db8::", "prefixLength": 64, "netDeviceIds": [], "fixed": []})
            st.rerun()
        c2.markdown("<div class='smallHint'>IPv6 子网列表：点击“编辑”进入弹窗；固定/自动分配分别对应 fixed / netDeviceIds。</div>", unsafe_allow_html=True)

    st.markdown("#### 子网列表")
    if len(subnets) == 0:
        st.info("暂无 IPv6 子网：请先新增。")

    for i, s in enumerate(list(subnets)):
        if not isinstance(s, dict):
            continue
        subnet = str(s.get("subnet", "?"))
        pl = str(s.get("prefixLength", "?"))

        card = st.container(border=True)
        with card:
            c0, c1, c2, c3 = st.columns([5.6, 1.2, 1.2, 1.2])
            nd_num = len(s.get("netDeviceIds", []) or []) + len(s.get("fixed", []) or [])
            c0.markdown(f"subnet：**{subnet} / {pl}**  ·  netdeviceNumber：**{nd_num}**")

            if c1.button("编辑", key=f"ipv6.edit.{i}", use_container_width=True):
                st.session_state.open_ipv6_dialog = True
                st.session_state.edit_ipv6_index = i
                st.rerun()
            if c2.button("复制", key=f"ipv6.copy.{i}", use_container_width=True):
                subnets.append(copy.deepcopy(s))
                st.rerun()
            if c3.button("删除", key=f"ipv6.del.{i}", use_container_width=True):
                subnets.pop(i)
                st.session_state.open_ipv6_dialog = False
                st.session_state.edit_ipv6_index = None
                st.rerun()

    if st.session_state.get("open_ipv6_dialog") and st.session_state.get("edit_ipv6_index") is not None:
        idx = int(st.session_state.edit_ipv6_index)
        if 0 <= idx < len(subnets):
            s = subnets[idx]

            @st.dialog(f"编辑 IPv6 子网（{s.get('subnet', '')}）")
            def ipv6_dialog():
                nonlocal subnets, s, idx

                all_nd = all_netdevices_from_links(st.session_state.data)
                used_global = used_netdevices_in_ipv6(st.session_state.data)

                c1, c2 = st.columns([2, 1])
                with c1:
                    s["subnet"] = st.text_input("subnet", value=str(s.get("subnet", "2001:db8::")), key=f"dlg.ipv6.{idx}.subnet")
                with c2:
                    s["prefixLength"] = int(
                        st.number_input(
                            "prefixLength",
                            min_value=0,
                            max_value=128,
                            step=1,
                            value=int(s.get("prefixLength", 64)),
                            key=f"dlg.ipv6.{idx}.pl",
                        )
                    )

                fixed_list = s.get("fixed", []) or []
                if not isinstance(fixed_list, list):
                    fixed_list = []
                auto_list = s.get("netDeviceIds", []) or []
                if not isinstance(auto_list, list):
                    auto_list = []

                in_this: Set[str] = set()
                for nd in auto_list:
                    if isinstance(nd, dict):
                        in_this.add(netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)))
                for fx in fixed_list:
                    nd = (fx or {}).get("netDeviceId", {})
                    if isinstance(nd, dict):
                        in_this.add(netdevice_key(nd.get("linkId", -1), nd.get("nodeId", -1)))

                available = [k for k in all_nd if (k not in used_global) or (k in in_this)]
                addable = [k for k in available if k not in in_this]

                st.divider()
                st.markdown("**fixed（固定地址）**")

                r = st.columns([3, 1, 1])
                sel = r[0].selectbox(
                    "选择 netDeviceId",
                    options=[None] + addable,
                    format_func=lambda x: "(选择)" if x is None else nd_label(x),
                    key=f"dlg.ipv6.{idx}.fixed.sel",
                )
                if r[1].button("新增", key=f"dlg.ipv6.{idx}.fixed.add", disabled=(sel is None), use_container_width=True):
                    link_id, node_id = parse_netdevice_key(sel)
                    fixed_list.append({"ipv6Address": "", "netDeviceId": {"nodeId": node_id, "linkId": link_id}})
                    s["fixed"] = fixed_list
                    st.rerun()
                if r[2].button("全部加入", key=f"dlg.ipv6.{idx}.fixed.addall", disabled=(len(addable) == 0), use_container_width=True):
                    for k in addable:
                        link_id, node_id = parse_netdevice_key(k)
                        fixed_list.append({"ipv6Address": "", "netDeviceId": {"nodeId": node_id, "linkId": link_id}})
                    s["fixed"] = fixed_list
                    st.rerun()

                for j, fx in enumerate(fixed_list):
                    nd = fx.get("netDeviceId", {}) if isinstance(fx.get("netDeviceId"), dict) else {}
                    k = netdevice_key(int(nd.get("linkId", -1)), int(nd.get("nodeId", -1)))
                    row = st.columns([2.6, 2.2, 1])
                    row[0].write(nd_label(k))
                    fx["ipv6Address"] = row[1].text_input(
                        "ipv6Address",
                        value=str(fx.get("ipv6Address", "")),
                        key=f"dlg.ipv6.{idx}.fixed.ip.{j}",
                        label_visibility="collapsed",
                    )
                    if row[2].button("删除", key=f"dlg.ipv6.{idx}.fixed.del.{j}", use_container_width=True):
                        fixed_list.pop(j)
                        s["fixed"] = fixed_list
                        st.rerun()

                st.divider()
                st.markdown("**netDeviceIds（自动分配）**")

                addable2 = [k for k in available if k not in in_this]
                r2 = st.columns([3, 1, 1])
                sel2 = r2[0].selectbox(
                    "选择 netDeviceId",
                    options=[None] + addable2,
                    format_func=lambda x: "(选择)" if x is None else nd_label(x),
                    key=f"dlg.ipv6.{idx}.auto.sel",
                )
                if r2[1].button("新增", key=f"dlg.ipv6.{idx}.auto.add", disabled=(sel2 is None), use_container_width=True):
                    link_id, node_id = parse_netdevice_key(sel2)
                    auto_list.append({"nodeId": node_id, "linkId": link_id})
                    s["netDeviceIds"] = auto_list
                    st.rerun()
                if r2[2].button("全部加入", key=f"dlg.ipv6.{idx}.auto.addall", disabled=(len(addable2) == 0), use_container_width=True):
                    for k in addable2:
                        link_id, node_id = parse_netdevice_key(k)
                        auto_list.append({"nodeId": node_id, "linkId": link_id})
                    s["netDeviceIds"] = auto_list
                    st.rerun()

                # preview
                try:
                    net = ipaddress.IPv6Network(f"{s['subnet']}/{int(s['prefixLength'])}", strict=False)
                    base_int = int(net.network_address) + 1
                except Exception:
                    net = None
                    base_int = 0

                for j, nd in enumerate(auto_list):
                    k = netdevice_key(int(nd.get("linkId", -1)), int(nd.get("nodeId", -1)))
                    row = st.columns([2.6, 2.2, 1])
                    row[0].write(nd_label(k))
                    preview = str(ipaddress.IPv6Address(base_int + j)) if net is not None else ""
                    row[1].caption(preview)
                    if row[2].button("删除", key=f"dlg.ipv6.{idx}.auto.del.{j}", use_container_width=True):
                        auto_list.pop(j)
                        s["netDeviceIds"] = auto_list
                        st.rerun()

                subnets[idx] = s
                st.session_state.data["ipv6Network"] = subnets

                st.divider()
                # required validation (schema)
                err_key = f"dlg.ipv6.{idx}.errs"
                prev_errs = st.session_state.get(err_key) or []
                if isinstance(prev_errs, list) and len(prev_errs) > 0:
                    st.error("必填项未完成：")
                    for e in prev_errs[:20]:
                        st.write(f"- {e}")
                    if len(prev_errs) > 20:
                        st.write(f"- ... 还有 {len(prev_errs)-20} 条")

                if st.button("关闭", key=f"dlg.ipv6.{idx}.close", use_container_width=True):
                    try:
                        schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
                        uni = load_unified_schema(schema_path)
                        item_sch = stage_schema(uni, "ipv6Network").get("items", {})
                        v_errs = schema_required_errors(s, item_sch, ["ipv6Network", idx])
                    except Exception:
                        v_errs = []

                    if v_errs:
                        st.session_state[err_key] = v_errs
                        st.rerun()
                    else:
                        st.session_state.pop(err_key, None)
                        st.session_state.open_ipv6_dialog = False
                        st.session_state.edit_ipv6_index = None
                        st.rerun()

            ipv6_dialog()


def render_routing(data: Dict[str, Any], ipver: str):
    # ipver: "ipv4" or "ipv6"
    if data.get("internet", {}).get("enableGlobalRouting", False):
        st.info("已启用 enableGlobalRouting：Routing 已跳过，导出空列表。")
        data["ipv4RoutingProtocol"] = []
        data["ipv6RoutingProtocol"] = []
        return

    key = "ipv4RoutingProtocol" if ipver == "ipv4" else "ipv6RoutingProtocol"
    list_key = "ipv4RoutingList" if ipver == "ipv4" else "ipv6RoutingList"

    entries = data.get(key, [])
    if not isinstance(entries, list):
        entries = []
    data[key] = entries

    nids = node_ids(data)

    head = st.container(border=True)
    with head:
        c1, c2 = st.columns([1.2, 8])
        if c1.button("新增", key=f"{key}.add", use_container_width=True):
            used = set()
            for it in entries:
                if isinstance(it, dict) and isinstance(it.get("nodeId"), int):
                    used.add(int(it.get("nodeId")))
            nid = pick_unused_from_candidates(nids, used)
            if nid is None:
                st.warning(f"{ipver.upper()} Routing：所有 nodeId 都已配置，无法新增。")
            else:
                entries.append({"nodeId": int(nid), list_key: []})
                st.rerun()
        c2.markdown("<div class='smallHint'>每个节点的 routingList：同一 type 只能出现一次（static/olsr）。</div>", unsafe_allow_html=True)

    st.markdown("#### 节点路由列表")
    if len(entries) == 0:
        st.info("暂无路由配置：请先新增。")

    order = sorted(range(len(entries)), key=lambda i: entries[i].get("nodeId", 0) if isinstance(entries[i], dict) else 0)

    for i in order:
        it = entries[i]
        if not isinstance(it, dict):
            continue
        nid = it.get("nodeId", "?")

        card = st.container(border=True)
        with card:
            c0, c1, c2, c3 = st.columns([5.6, 1.2, 1.2, 1.2])
            types = []
            for p in (it.get(list_key, []) or []):
                if isinstance(p, dict) and p.get("type"):
                    types.append(str(p.get("type")))
            type_str = " / ".join(types) if len(types) else "(空)"
            c0.markdown(f"nodeId：**{nid}**  {list_key}: **{type_str}**")

            if c1.button("编辑", key=f"{key}.edit.{i}", use_container_width=True):
                st.session_state.open_route_dialog = True
                st.session_state.edit_route_kind = ipver
                st.session_state.edit_route_index = i
                st.rerun()
            if c2.button("复制", key=f"{key}.copy.{i}", use_container_width=True):
                entries.append(copy.deepcopy(it))
                st.rerun()
            if c3.button("删除", key=f"{key}.del.{i}", use_container_width=True):
                entries.pop(i)
                st.session_state.open_route_dialog = False
                st.session_state.edit_route_index = None
                st.rerun()

    if st.session_state.get("open_route_dialog") and st.session_state.get("edit_route_kind") == ipver and st.session_state.get("edit_route_index") is not None:
        idx = int(st.session_state.edit_route_index)
        if 0 <= idx < len(entries):
            it = entries[idx]

            @st.dialog(f"编辑 {ipver.upper()} 路由（nodeId {it.get('nodeId')}）")
            def route_dialog():
                nonlocal entries, it, idx

                nids2 = node_ids(st.session_state.data) or [0]
                # nodeId 必须唯一：可选项排除其它条目占用的 nodeId（仍保留当前值）
                used_other: Set[int] = set()
                for j, it2 in enumerate(entries):
                    if j == idx:
                        continue
                    if isinstance(it2, dict) and isinstance(it2.get("nodeId"), int):
                        used_other.add(int(it2.get("nodeId")))
                cur_nid = int(it.get("nodeId")) if isinstance(it.get("nodeId"), int) else (nids2[0] if nids2 else 0)
                opts = [cur_nid] + [x for x in nids2 if isinstance(x, int) and x not in used_other and x != cur_nid]
                it["nodeId"] = int(
                    st.selectbox(
                        "nodeId",
                        opts,
                        index=0,
                        key=f"dlg.{key}.{idx}.nodeId",
                    )
                )

                lst = it.get(list_key, []) or []
                if not isinstance(lst, list):
                    lst = []

                allowed_types = ["static", "olsr"] if ipver == "ipv4" else ["static"]

                st.divider()
                st.markdown(f"**{list_key}**")

                a1, a2 = st.columns([3.0, 1.2])
                tsel = a1.selectbox("type", allowed_types, key=f"dlg.{key}.{idx}.add.type")
                if a2.button("新增", key=f"dlg.{key}.{idx}.add.go", use_container_width=True):
                    if any(isinstance(p, dict) and p.get("type") == tsel for p in lst):
                        st.warning(f"同一节点不允许重复 type：{tsel}")
                    else:
                        proto: Dict[str, Any] = {"type": tsel, "priority": 0}
                        if tsel == "static":
                            proto["routes"] = []
                        if tsel == "olsr":
                            proto.setdefault("helloInterval", "2s")
                            proto.setdefault("tcInterval", "5s")
                            proto.setdefault("hnaInterval", "5s")
                            proto.setdefault("willingness", 3)
                            proto.setdefault("hnaNetworks", [])
                        lst.append(proto)
                        it[list_key] = lst
                        st.rerun()

                for j, p in enumerate(list(lst)):
                    if not isinstance(p, dict):
                        continue
                    t = str(p.get("type", ""))
                    pri = int(p.get("priority", 0)) if isinstance(p.get("priority", 0), int) else 0

                    row = st.container(border=True)
                    with row:
                        c0, c2, c3 = st.columns([5.4, 1.3, 1.3])
                        c0.markdown(f"type: **{t}**\u00A0\u00A0\u00A0priority: **{pri}**")

                        open_key = f"dlg.{key}.{idx}.p.open.{j}"
                        if open_key not in st.session_state:
                            st.session_state[open_key] = False

                        if c2.button("编辑", key=f"dlg.{key}.{idx}.p.edit.{j}", use_container_width=True):
                            st.session_state[open_key] = True
                            st.rerun()

                        if c3.button("删除", key=f"dlg.{key}.{idx}.p.del.{j}", use_container_width=True):
                            lst.pop(j)
                            it[list_key] = lst
                            st.rerun()

                        if st.session_state.get(open_key):
                            box = st.container(border=True)
                            with box:
                                p["priority"] = int(
                                    st.number_input(
                                        "priority",
                                        min_value=0,
                                        step=1,
                                        value=int(p.get("priority", 0)),
                                        key=f"dlg.{key}.{idx}.p.{j}.priority",
                                    )
                                )

                                if t == "static":
                                    st.markdown("**routes**")
                                    routes = p.get("routes", []) or []
                                    if not isinstance(routes, list):
                                        routes = []

                                    add = st.container(border=True)
                                    with add:
                                        st.caption("新增 route")

                                        if ipver == "ipv4":
                                            # header
                                            h1 = st.columns([3.0, 2.0])
                                            h1[0].caption("ipv4Address")
                                            h1[1].caption("mask")

                                            r1 = st.columns([3.0, 2.0])
                                            ipv4_addr = r1[0].text_input(
                                                "ipv4Address",
                                                value="",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt.add.addr",
                                                label_visibility="collapsed",
                                                placeholder="例如 10.0.0.2",
                                            )
                                            mask = r1[1].text_input(
                                                "mask",
                                                value="255.255.255.0",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt.add.mask",
                                                label_visibility="collapsed",
                                                placeholder="例如 255.255.255.0",
                                            )

                                            h2 = st.columns([3.0, 2.0, 1.2])
                                            h2[0].caption("nextHop")
                                            h2[1].caption("nextLinkId")
                                            h2[2].caption("操作")

                                            r2 = st.columns([3.0, 2.0, 1.2])
                                            nh = r2[0].text_input(
                                                "nextHop",
                                                value="",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt.add.nh",
                                                label_visibility="collapsed",
                                                placeholder="例如 10.0.0.1",
                                            )
                                            nlk = int(
                                                r2[1].number_input(
                                                    "nextLinkId",
                                                    min_value=0,
                                                    step=1,
                                                    value=0,
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt.add.lid",
                                                    label_visibility="collapsed",
                                                )
                                            )
                                            if r2[2].button(
                                                "新增",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt.add.go",
                                                use_container_width=True,
                                            ):
                                                routes.append(
                                                    {
                                                        "ipv4Address": ipv4_addr.strip(),
                                                        "mask": mask.strip(),
                                                        "nextHop": nh.strip(),
                                                        "nextLinkId": nlk,
                                                    }
                                                )
                                                p["routes"] = routes
                                                st.rerun()
                                        else:
                                            h1 = st.columns([3.0, 1.5])
                                            h1[0].caption("dest")
                                            h1[1].caption("prefixLength")

                                            r1 = st.columns([3.0, 1.5])
                                            dest = r1[0].text_input(
                                                "dest",
                                                value="",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt6.add.dest",
                                                label_visibility="collapsed",
                                                placeholder="例如 2001:db8::",
                                            )
                                            pl = int(
                                                r1[1].number_input(
                                                    "prefixLength",
                                                    min_value=0,
                                                    max_value=128,
                                                    step=1,
                                                    value=64,
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt6.add.pl",
                                                    label_visibility="collapsed",
                                                )
                                            )

                                            h2 = st.columns([3.0, 2.0, 1.2])
                                            h2[0].caption("nextHop")
                                            h2[1].caption("nextLinkId")
                                            h2[2].caption("操作")

                                            r2 = st.columns([3.0, 2.0, 1.2])
                                            nh = r2[0].text_input(
                                                "nextHop",
                                                value="",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt6.add.nh",
                                                label_visibility="collapsed",
                                                placeholder="例如 2001:db8::1",
                                            )
                                            nlk = int(
                                                r2[1].number_input(
                                                    "nextLinkId",
                                                    min_value=0,
                                                    step=1,
                                                    value=0,
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt6.add.lid",
                                                    label_visibility="collapsed",
                                                )
                                            )
                                            if r2[2].button(
                                                "新增",
                                                key=f"dlg.{key}.{idx}.p.{j}.rt6.add.go",
                                                use_container_width=True,
                                            ):
                                                routes.append(
                                                    {
                                                        "dest": dest.strip(),
                                                        "prefixLength": pl,
                                                        "nextHop": nh.strip(),
                                                        "nextLinkId": nlk,
                                                    }
                                                )
                                                p["routes"] = routes
                                                st.rerun()

                                    # existing routes
                                    if routes:
                                        st.caption("现有 routes")

                                    for ri, r in enumerate(list(routes)):
                                        if not isinstance(r, dict):
                                            continue

                                        box = st.container(border=True)
                                        with box:
                                            if ipver == "ipv4":
                                                r1 = st.columns([3.0, 2.0])
                                                r["ipv4Address"] = r1[0].text_input(
                                                    "ipv4Address",
                                                    value=str(r.get("ipv4Address", "")),
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt.{ri}.addr",
                                                    label_visibility="collapsed",
                                                    placeholder="ipv4Address",
                                                )
                                                r["mask"] = r1[1].text_input(
                                                    "mask",
                                                    value=str(r.get("mask", "255.255.255.0")),
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt.{ri}.mask",
                                                    label_visibility="collapsed",
                                                    placeholder="mask",
                                                )

                                                r2 = st.columns([3.0, 2.0, 1.2])
                                                r["nextHop"] = r2[0].text_input(
                                                    "nextHop",
                                                    value=str(r.get("nextHop", "")),
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt.{ri}.nh",
                                                    label_visibility="collapsed",
                                                    placeholder="nextHop",
                                                )
                                                r["nextLinkId"] = int(
                                                    r2[1].number_input(
                                                        "nextLinkId",
                                                        min_value=0,
                                                        step=1,
                                                        value=int(r.get("nextLinkId", 0)),
                                                        key=f"dlg.{key}.{idx}.p.{j}.rt.{ri}.lid",
                                                        label_visibility="collapsed",
                                                    )
                                                )
                                                if r2[2].button(
                                                    "删除",
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt.{ri}.del",
                                                    use_container_width=True,
                                                ):
                                                    routes.pop(ri)
                                                    p["routes"] = routes
                                                    st.rerun()
                                            else:
                                                r1 = st.columns([3.0, 1.5])
                                                r["dest"] = r1[0].text_input(
                                                    "dest",
                                                    value=str(r.get("dest", "")),
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt6.{ri}.dest",
                                                    label_visibility="collapsed",
                                                    placeholder="dest",
                                                )
                                                r["prefixLength"] = int(
                                                    r1[1].number_input(
                                                        "prefixLength",
                                                        min_value=0,
                                                        max_value=128,
                                                        step=1,
                                                        value=int(r.get("prefixLength", 64)),
                                                        key=f"dlg.{key}.{idx}.p.{j}.rt6.{ri}.pl",
                                                        label_visibility="collapsed",
                                                    )
                                                )

                                                r2 = st.columns([3.0, 2.0, 1.2])
                                                r["nextHop"] = r2[0].text_input(
                                                    "nextHop",
                                                    value=str(r.get("nextHop", "")),
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt6.{ri}.nh",
                                                    label_visibility="collapsed",
                                                    placeholder="nextHop",
                                                )
                                                r["nextLinkId"] = int(
                                                    r2[1].number_input(
                                                        "nextLinkId",
                                                        min_value=0,
                                                        step=1,
                                                        value=int(r.get("nextLinkId", 0)),
                                                        key=f"dlg.{key}.{idx}.p.{j}.rt6.{ri}.lid",
                                                        label_visibility="collapsed",
                                                    )
                                                )
                                                if r2[2].button(
                                                    "删除",
                                                    key=f"dlg.{key}.{idx}.p.{j}.rt6.{ri}.del",
                                                    use_container_width=True,
                                                ):
                                                    routes.pop(ri)
                                                    p["routes"] = routes
                                                    st.rerun()

                                    p["routes"] = routes

                                if t == "olsr":
                                    st.markdown("**olsr 参数**")
                                    cA, cB, cC = st.columns(3)
                                    p["helloInterval"] = cA.text_input("helloInterval", value=str(p.get("helloInterval", "2s")), key=f"dlg.{key}.{idx}.p.{j}.olsr.hi")
                                    p["tcInterval"] = cB.text_input("tcInterval", value=str(p.get("tcInterval", "5s")), key=f"dlg.{key}.{idx}.p.{j}.olsr.tci")
                                    p["hnaInterval"] = cC.text_input("hnaInterval", value=str(p.get("hnaInterval", "5s")), key=f"dlg.{key}.{idx}.p.{j}.olsr.hnai")
                                    p["willingness"] = int(
                                        st.number_input("willingness", min_value=0, step=1, value=int(p.get("willingness", 3)), key=f"dlg.{key}.{idx}.p.{j}.olsr.w")
                                    )

                                    st.markdown("**hnaNetworks**")
                                    hnas = p.get("hnaNetworks", []) or []
                                    if not isinstance(hnas, list):
                                        hnas = []

                                    add = st.container(border=True)
                                    with add:
                                        a1, a2, a3 = st.columns([2.4, 2.0, 1.0])
                                        net = a1.text_input("network", value="", key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.add.net")
                                        mask = a2.text_input("mask", value="255.255.255.0", key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.add.mask")
                                        if a3.button("新增", key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.add.go", use_container_width=True):
                                            hnas.append({"network": net.strip(), "mask": mask.strip()})
                                            p["hnaNetworks"] = hnas
                                            st.rerun()

                                    if len(hnas) == 0:
                                        st.info("暂无 hnaNetworks：可在上方新增。")

                                    for hi, h in enumerate(list(hnas)):
                                        if not isinstance(h, dict):
                                            continue
                                        rr = st.columns([2.4, 2.0, 1.0])
                                        h["network"] = rr[0].text_input("network", value=str(h.get("network", "")), key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.{hi}.net", label_visibility="collapsed")
                                        h["mask"] = rr[1].text_input("mask", value=str(h.get("mask", "")), key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.{hi}.mask", label_visibility="collapsed")
                                        if rr[2].button("删除", key=f"dlg.{key}.{idx}.p.{j}.olsr.hna.{hi}.del", use_container_width=True):
                                            hnas.pop(hi)
                                            p["hnaNetworks"] = hnas
                                            st.rerun()

                                    p["hnaNetworks"] = hnas

                                lst[j] = p
                                b1, b2 = st.columns([1.2, 1.2])
                                if b1.button("关闭", key=f"dlg.{key}.{idx}.p.{j}.close", use_container_width=True):
                                    st.session_state[open_key] = False
                                    st.rerun()
                                if b2.button("保存并关闭", key=f"dlg.{key}.{idx}.p.{j}.saveclose", use_container_width=True):
                                    lst[j] = p
                                    it[list_key] = lst
                                    st.session_state[open_key] = False
                                    st.rerun()

                it[list_key] = lst
                entries[idx] = it
                st.session_state.data[key] = entries

                st.divider()
                if st.button("关闭", key=f"dlg.{key}.{idx}.close", use_container_width=True):
                    st.session_state.open_route_dialog = False
                    st.session_state.edit_route_index = None
                    st.rerun()

            route_dialog()


def render_mobility(data: Dict[str, Any]):
    mob = data.get("mobility", [])
    if not isinstance(mob, list):
        mob = []
    data["mobility"] = mob

    head = st.container(border=True)
    with head:
        c1, c2 = st.columns([1.2, 8])
        if c1.button("新增", key="mob.add", use_container_width=True):
            nids = node_ids(data)
            used = set()
            for it in mob:
                if isinstance(it, dict) and isinstance(it.get("nodeId"), int):
                    used.add(int(it.get("nodeId")))
            nid = pick_unused_from_candidates(nids, used)
            if nid is None:
                st.warning("mobility：所有 nodeId 都已配置，无法新增。")
            else:
                mob.append({"nodeId": int(nid), "type": "ConstantPositionMobilityModel", "position": {"x": 0.0, "y": 0.0, "z": 0.0}})
                st.rerun()
        c2.markdown("<div class='smallHint'>移动性列表：显示 nodeId + type；点击“编辑”进入弹窗。</div>", unsafe_allow_html=True)

    st.markdown("#### 条目列表")
    if len(mob) == 0:
        st.info("暂无移动性配置：请先新增。")

    order = sorted(range(len(mob)), key=lambda i: mob[i].get("nodeId", 0) if isinstance(mob[i], dict) else 0)

    for i in order:
        m = mob[i]
        if not isinstance(m, dict):
            continue
        card = st.container(border=True)
        with card:
            c0, c1, c2, c3 = st.columns([5.6, 1.2, 1.2, 1.2])
            c0.markdown(f"nodeId：**{m.get('nodeId', '?')}**  type: **{m.get('type', '?')}**")
            if c1.button("编辑", key=f"mob.edit.{i}", use_container_width=True):
                st.session_state.open_mob_dialog = True
                st.session_state.edit_mob_index = i
                st.rerun()
            if c2.button("复制", key=f"mob.copy.{i}", use_container_width=True):
                mob.append(copy.deepcopy(m))
                st.rerun()
            if c3.button("删除", key=f"mob.del.{i}", use_container_width=True):
                mob.pop(i)
                st.session_state.open_mob_dialog = False
                st.session_state.edit_mob_index = None
                st.rerun()

    if st.session_state.get("open_mob_dialog") and st.session_state.get("edit_mob_index") is not None:
        idx = int(st.session_state.edit_mob_index)
        if 0 <= idx < len(mob):
            m = mob[idx]

            @st.dialog(f"编辑移动性（nodeId {m.get('nodeId')}）")
            def mob_dialog():
                nonlocal mob, m, idx

                nids = node_ids(st.session_state.data) or [0]
                # nodeId 必须唯一：可选项排除其它条目占用的 nodeId（仍保留当前值）
                used_other: Set[int] = set()
                for j, it2 in enumerate(mob):
                    if j == idx:
                        continue
                    if isinstance(it2, dict) and isinstance(it2.get("nodeId"), int):
                        used_other.add(int(it2.get("nodeId")))
                cur_nid = int(m.get("nodeId")) if isinstance(m.get("nodeId"), int) else (nids[0] if nids else 0)
                opts = [cur_nid] + [x for x in nids if isinstance(x, int) and x not in used_other and x != cur_nid]
                m["nodeId"] = int(
                    st.selectbox(
                        "nodeId",
                        opts,
                        index=0,
                        key=f"dlg.mob.{idx}.nodeId",
                    )
                )
                t = st.selectbox(
                    "type",
                    ["ConstantPositionMobilityModel", "WaypointMobilityModel"],
                    index=0 if m.get("type") == "ConstantPositionMobilityModel" else 1,
                    key=f"dlg.mob.{idx}.type",
                )
                if t != m.get("type"):
                    if t == "ConstantPositionMobilityModel":
                        m = {"nodeId": m.get("nodeId"), "type": t, "position": {"x": 0.0, "y": 0.0, "z": 0.0}}
                    else:
                        m = {"nodeId": m.get("nodeId"), "type": t, "position": {"x": 0.0, "y": 0.0, "z": 0.0}, "waypoints": []}
                    mob[idx] = m
                    st.rerun()

                pos = m.get("position", {}) if isinstance(m.get("position"), dict) else {"x": 0.0, "y": 0.0, "z": 0.0}
                c1, c2, c3 = st.columns(3)
                pos["x"] = float(c1.number_input("初始位置 x (m)", value=float(pos.get("x", 0.0)), key=f"dlg.mob.{idx}.x"))
                pos["y"] = float(c2.number_input("初始位置 y (m)", value=float(pos.get("y", 0.0)), key=f"dlg.mob.{idx}.y"))
                pos["z"] = float(c3.number_input("初始位置 z (m)", value=float(pos.get("z", 0.0)), key=f"dlg.mob.{idx}.z"))
                m["position"] = pos

                if m.get("type") == "WaypointMobilityModel":
                    wps = m.get("waypoints", []) or []
                    if not isinstance(wps, list):
                        wps = []
                    st.divider()
                    st.markdown("**waypoints**")
                    if st.button("新增 waypoint", key=f"dlg.mob.{idx}.wp.add", use_container_width=True):
                        wps.append({"time": 0.0, "x": pos["x"], "y": pos["y"], "z": pos["z"]})
                        m["waypoints"] = wps
                        st.rerun()
                    # 表头：x/y/z/time
                    hdr = st.columns([1, 1, 1, 1, 1])
                    hdr[0].caption("x (m)")
                    hdr[1].caption("y (m)")
                    hdr[2].caption("z (m)")
                    hdr[3].caption("time (s)")
                    for j, wp in enumerate(wps):
                        row = st.columns([1, 1, 1, 1, 1])
                        wp["x"] = float(row[0].number_input("x", value=float(wp.get("x", 0.0)), key=f"dlg.mob.{idx}.wp.{j}.x", label_visibility="collapsed"))
                        wp["y"] = float(row[1].number_input("y", value=float(wp.get("y", 0.0)), key=f"dlg.mob.{idx}.wp.{j}.y", label_visibility="collapsed"))
                        wp["z"] = float(row[2].number_input("z", value=float(wp.get("z", 0.0)), key=f"dlg.mob.{idx}.wp.{j}.z", label_visibility="collapsed"))
                        wp["time"] = float(row[3].number_input("time", min_value=0.0, value=float(wp.get("time", 0.0)), key=f"dlg.mob.{idx}.wp.{j}.t", label_visibility="collapsed"))
                        if row[4].button("删除", key=f"dlg.mob.{idx}.wp.{j}.del", use_container_width=True):
                            wps.pop(j)
                            m["waypoints"] = wps
                            st.rerun()

                mob[idx] = m
                st.session_state.data["mobility"] = mob

                st.divider()
                if st.button("关闭", key=f"dlg.mob.{idx}.close", use_container_width=True):
                    st.session_state.open_mob_dialog = False
                    st.session_state.edit_mob_index = None
                    st.rerun()

            mob_dialog()


def render_applications(data: Dict[str, Any]):
    apps = data.get("applications", [])
    if not isinstance(apps, list):
        apps = []
    data["applications"] = apps
    # 兼容旧格式：remote.netDeviceId -> socket.netDeviceId
    for app in apps:
        if not isinstance(app, dict):
            continue
        remote = app.get("remote")
        if isinstance(remote, dict) and isinstance(remote.get("netDeviceId"), dict):
            sock = app.get("socket", {}) if isinstance(app.get("socket"), dict) else {}
            sock.setdefault("netDeviceId", remote.get("netDeviceId"))
            app["socket"] = sock
            app.pop("remote", None)

    head = st.container(border=True)
    with head:
        c1, c2 = st.columns([1.2, 8])
        if c1.button("新增", key="app.add", use_container_width=True):
            nid = node_ids(data)[0] if node_ids(data) else 0
            app_id = new_app_id_for_node(apps, int(nid))
            apps.append(
                {
                    "nodeId": nid,
                    "applicationId": app_id,
                    "type": "UdpEchoClient",
                    "socket": {"type": "ipv4", "port": 9},
                    "startTime": "0.5s",
                    "stopTime": "40.0s",
                    "packetSize": 1024,
                    "maxPackets": 500,
                    "interval": "0.1s",
                }
            )
            st.rerun()
        c2.markdown("<div class='smallHint'>业务列表：仅显示 nodeId / applicationId；点击“编辑”进入弹窗。</div>", unsafe_allow_html=True)

    st.markdown("#### 条目列表")
    if len(apps) == 0:
        st.info("暂无业务配置：请先新增。")

    order = sorted(
        range(len(apps)),
        key=lambda i: (
            apps[i].get("nodeId", 0) if isinstance(apps[i], dict) else 0,
            apps[i].get("applicationId", 0) if isinstance(apps[i], dict) else 0,
        ),
    )

    for i in order:
        a = apps[i]
        if not isinstance(a, dict):
            continue

        card = st.container(border=True)
        with card:
            c0, c1, c2, c3, c4 = st.columns([2.8, 2.8, 1.2, 1.2, 1.2])
            c0.markdown(f"nodeId：**{a.get('nodeId', '?')}**")
            c1.markdown(f"applicationId：**{a.get('applicationId', '?')}**  ·  type：**{a.get('type', '?')}**")

            if c2.button("编辑", key=f"app.edit.{i}", use_container_width=True):
                st.session_state.open_app_dialog = True
                st.session_state.edit_app_index = i
                st.rerun()
            if c3.button("复制", key=f"app.copy.{i}", use_container_width=True):
                it = copy.deepcopy(a)
                nid = int(it.get("nodeId", 0)) if isinstance(it.get("nodeId"), int) else 0
                it["applicationId"] = new_app_id_for_node(apps, nid)
                apps.append(it)
                st.rerun()
            if c4.button("删除", key=f"app.del.{i}", use_container_width=True):
                apps.pop(i)
                st.session_state.open_app_dialog = False
                st.session_state.edit_app_index = None
                st.rerun()

    if st.session_state.get("open_app_dialog") and st.session_state.get("edit_app_index") is not None:
        idx = int(st.session_state.edit_app_index)
        if 0 <= idx < len(apps):
            a = apps[idx]

            @st.dialog(f"编辑业务（nodeId {a.get('nodeId')} / applicationId {a.get('applicationId')}）")
            def app_dialog():
                nonlocal apps, a, idx

                # 兼容旧格式：remote.netDeviceId -> socket.netDeviceId
                if isinstance(a.get("remote"), dict) and isinstance((a.get("remote") or {}).get("netDeviceId"), dict):
                    sock0 = a.get("socket", {}) if isinstance(a.get("socket"), dict) else {}
                    sock0.setdefault("netDeviceId", (a.get("remote") or {}).get("netDeviceId"))
                    a["socket"] = sock0
                    a.pop("remote", None)

                def _sanitize_app_for_type(app: Dict[str, Any]) -> None:
                    t = str(app.get("type", ""))
                    base = {"nodeId", "applicationId", "type", "socket", "startTime", "stopTime"}
                    if t == "UdpEchoClient":
                        allowed = base | {"packetSize", "maxPackets", "interval"}
                    elif t == "UdpEchoServer":
                        allowed = base
                    elif t == "OnOff":
                        allowed = base | {"protocol", "packetSize", "dataRate"}
                    elif t == "PacketSink":
                        allowed = base | {"protocol"}
                    else:
                        allowed = set(app.keys())

                    # drop legacy
                    app.pop("remote", None)

                    # drop irrelevant fields (避免 type 切换后残留 interval 等字段)
                    for k in list(app.keys()):
                        if k not in allowed:
                            app.pop(k, None)

                    # ensure socket basic structure
                    sock = app.get("socket", {}) if isinstance(app.get("socket"), dict) else {}
                    sock.setdefault("type", "ipv4")
                    sock.setdefault("port", 9)
                    app["socket"] = sock

                    # ensure base defaults
                    app.setdefault("startTime", "0.5s")
                    app.setdefault("stopTime", "40.0s")

                    # defaults per type
                    if t == "UdpEchoClient":
                        app.setdefault("packetSize", 1024)
                        app.setdefault("maxPackets", 500)
                        app.setdefault("interval", "0.1s")
                    elif t == "OnOff":
                        app.setdefault("protocol", "ns3::UdpSocketFactory")
                        app.setdefault("packetSize", 1024)
                        app.setdefault("dataRate", "500Kbps")
                    elif t == "PacketSink":
                        app.setdefault("protocol", "ns3::UdpSocketFactory")

                nids = node_ids(st.session_state.data) or [0]
                a["nodeId"] = int(
                    st.selectbox(
                        "nodeId",
                        nids,
                        index=(nids.index(a.get("nodeId")) if a.get("nodeId") in nids else 0),
                        key=f"dlg.app.{idx}.nodeId",
                        help="必填：该业务所属的节点 nodeId。",
                    )
                )
                a["applicationId"] = int(
                    st.number_input(
                        "applicationId",
                        min_value=0,
                        step=1,
                        value=int(a.get("applicationId", 0)),
                        key=f"dlg.app.{idx}.id",
                        help="必填：业务编号。建议同一 nodeId 内不重复。",
                    )
                )

                t_old = str(a.get("type", "UdpEchoClient"))
                a["type"] = st.selectbox(
                    "type",
                    ["UdpEchoClient", "UdpEchoServer", "OnOff", "PacketSink"],
                    index=(["UdpEchoClient", "UdpEchoServer", "OnOff", "PacketSink"].index(t_old) if t_old in ["UdpEchoClient", "UdpEchoServer", "OnOff", "PacketSink"] else 0),
                    key=f"dlg.app.{idx}.type",
                    help="必填：业务类型。不同类型拥有不同字段。",
                )

                # sanitize when type changed
                if str(a.get("type", "")) != t_old:
                    _sanitize_app_for_type(a)

                # always sanitize once (避免旧数据残留)
                _sanitize_app_for_type(a)

                sock = a.get("socket", {}) if isinstance(a.get("socket"), dict) else {}
                c1, c2 = st.columns([1, 1])
                sock["type"] = c1.selectbox(
                    "socket.type",
                    ["ipv4", "ipv6"],
                    index=0 if sock.get("type", "ipv4") == "ipv4" else 1,
                    key=f"dlg.app.{idx}.sock.type",
                    help="必填：socket 地址族。",
                )
                sock["port"] = int(
                    c2.number_input(
                        "socket.port",
                        min_value=0,
                        step=1,
                        value=int(sock.get("port", 9)),
                        key=f"dlg.app.{idx}.sock.port",
                        help="必填：业务端口号。",
                    )
                )

                # 可选：socket.netDeviceId
                all_nd = all_netdevices_from_links(st.session_state.data)
                cur_nd = sock.get("netDeviceId", {}) if isinstance(sock.get("netDeviceId"), dict) else {}
                cur_key = None
                if cur_nd:
                    cur_key = netdevice_key(int(cur_nd.get("linkId", -1)), int(cur_nd.get("nodeId", -1)))
                opts = [None] + all_nd
                sel = st.selectbox(
                    "socket.netDeviceId（可选）",
                    opts,
                    index=(opts.index(cur_key) if (cur_key in opts) else 0),
                    format_func=lambda x: "(不指定)" if x is None else nd_label(x),
                    key=f"dlg.app.{idx}.sock.nd",
                    help="可选：指定业务所使用的网络接口（linkId,nodeId）。一般客户端/发送端需要设置。",
                )
                if sel is None:
                    sock.pop("netDeviceId", None)
                else:
                    rid, rnid = parse_netdevice_key(sel)
                    sock["netDeviceId"] = {"nodeId": rnid, "linkId": rid}

                a["socket"] = sock

                c1, c2 = st.columns(2)
                a["startTime"] = c1.text_input(
                    "startTime",
                    value=str(a.get("startTime", "0.5s")),
                    key=f"dlg.app.{idx}.start",
                    help="必填：业务开始时间，例如 0.5s。",
                )
                a["stopTime"] = c2.text_input(
                    "stopTime",
                    value=str(a.get("stopTime", "40.0s")),
                    key=f"dlg.app.{idx}.stop",
                    help="必填：业务结束时间，例如 40.0s。",
                )

                if a["type"] == "UdpEchoClient":
                    c1, c2, c3 = st.columns(3)
                    a["packetSize"] = int(c1.number_input("packetSize", min_value=0, step=1, value=int(a.get("packetSize", 1024)), key=f"dlg.app.{idx}.uec.ps", help="必填：单包大小（Bytes）。"))
                    a["maxPackets"] = int(c2.number_input("maxPackets", min_value=0, step=1, value=int(a.get("maxPackets", 500)), key=f"dlg.app.{idx}.uec.mp", help="必填：最大发送包数。"))
                    a["interval"] = c3.text_input("interval", value=str(a.get("interval", "0.1s")), key=f"dlg.app.{idx}.uec.intv", help="必填：发送间隔，例如 0.1s。")

                elif a["type"] == "OnOff":
                    c1, c2 = st.columns(2)
                    a["protocol"] = st.text_input("protocol", value=str(a.get("protocol", "ns3::UdpSocketFactory")), key=f"dlg.app.{idx}.onoff.proto", help="可选/推荐：协议工厂 TypeId（常用 ns3::UdpSocketFactory）。")
                    a["packetSize"] = int(c2.number_input("packetSize", min_value=0, step=1, value=int(a.get("packetSize", 1024)), key=f"dlg.app.{idx}.onoff.ps", help="必填：单包大小（Bytes）。"))
                    a["dataRate"] = c1.text_input("dataRate", value=str(a.get("dataRate", "500Kbps")), key=f"dlg.app.{idx}.onoff.dr", help="必填：发送速率，例如 500Kbps。")

                elif a["type"] == "PacketSink":
                    a["protocol"] = st.text_input("protocol", value=str(a.get("protocol", "ns3::UdpSocketFactory")), key=f"dlg.app.{idx}.ps.proto", help="必填：协议工厂 TypeId（常用 ns3::UdpSocketFactory）。")

                # UdpEchoServer 无额外字段

                apps[idx] = a
                st.session_state.data["applications"] = apps

                # Show last validation errors
                err_key = f"dlg.app.{idx}.errs"
                prev_errs = st.session_state.get(err_key) or []
                if isinstance(prev_errs, list) and len(prev_errs) > 0:
                    st.error("必填项未完成：")
                    for e in prev_errs[:20]:
                        st.write(f"- {e}")
                    if len(prev_errs) > 20:
                        st.write(f"- ... 还有 {len(prev_errs)-20} 条")

                st.divider()
                b1, b2 = st.columns([1, 1])
                if b1.button("关闭", key=f"dlg.app.{idx}.close", use_container_width=True):
                    st.session_state.open_app_dialog = False
                    st.session_state.edit_app_index = None
                    st.rerun()

                if b2.button("保存并关闭", key=f"dlg.app.{idx}.saveclose", use_container_width=True):
                    v_errs: List[str] = []

                    # duplicate check for (nodeId, applicationId)
                    pair = (int(a.get("nodeId", -1)), int(a.get("applicationId", -1)))
                    for j, other in enumerate(apps):
                        if j == idx or not isinstance(other, dict):
                            continue
                        if (int(other.get("nodeId", -2)), int(other.get("applicationId", -2))) == pair:
                            v_errs.append(f"applications：nodeId={pair[0]} 的 applicationId={pair[1]} 已存在（条目索引 {j}）。")
                            break

                    try:
                        schema_path = st.session_state.get("io.schema.path", DEFAULT_SCHEMA_PATH)
                        uni = load_unified_schema(schema_path)
                        apps_sch = stage_schema(uni, "applications")
                        items_sch = apps_sch.get("items", {}) if isinstance(apps_sch, dict) else {}
                        picked = _schema_pick_oneof(items_sch.get("oneOf", []) or [], {"type": str(a.get("type", ""))})
                        v_errs.extend(schema_required_errors(a, picked, ["applications", idx]))
                    except Exception:
                        pass

                    if v_errs:
                        st.session_state[err_key] = v_errs
                        st.rerun()
                    else:
                        st.session_state.pop(err_key, None)
                        st.session_state.open_app_dialog = False
                        st.session_state.edit_app_index = None
                        st.rerun()
            app_dialog()


def render_simulator(data: Dict[str, Any]):
    sim = data.get("simulator", {}) or {}
    if not isinstance(sim, dict):
        sim = {}
    data["simulator"] = sim

    st.markdown("### Simulator")

    # ===== Basic =====
    box = st.container(border=True)
    with box:
        c1, c2, c3, c4 = st.columns([2.4, 2.0, 1.6, 1.6])
        sim["simName"] = c1.text_input("simName", value=str(sim.get("simName", "sim1")), key="sim.name")
        sim["duration"] = c2.text_input("duration", value=str(sim.get("duration", "10s")), key="sim.duration")
        sim["seed"] = int(c3.number_input("seed", min_value=0, step=1, value=int(sim.get("seed", 1)), key="sim.seed"))
        sim["run"] = int(c4.number_input("run", min_value=0, step=1, value=int(sim.get("run", 1)), key="sim.run"))
        sim["info"] = st.text_area(
            "info（可选）",
            value=str(sim.get("info", "")),
            key="sim.info",
            help="关于这次仿真的简介或文件说明。",
        )
        if isinstance(sim.get("info"), str) and sim["info"].strip() == "":
            sim.pop("info", None)

    # ===== Log =====
    st.markdown("#### log")
    logs = sim.get("log", []) or []
    if not isinstance(logs, list):
        logs = []
    sim["log"] = logs

    add_log = st.container(border=True)
    with add_log:
        a1, a2, a3 = st.columns([2.8, 2.0, 1.2])
        comp = a1.text_input("component", value="", placeholder="例如：UdpEchoClientApplication", key="sim.log.add.comp")
        level = a2.selectbox(
            "level",
            ["LOG_LEVEL_ERROR", "LOG_LEVEL_WARN", "LOG_LEVEL_INFO", "LOG_LEVEL_DEBUG", "LOG_LEVEL_FUNCTION"],
            index=2,
            key="sim.log.add.level",
        )
        if a3.button("新增", key="sim.log.add", disabled=(comp.strip() == ""), use_container_width=True):
            logs.append({"component": comp.strip(), "level": level})
            sim["log"] = logs
            st.rerun()

    show_log = st.container(border=True)
    with show_log:
        st.markdown("**现有 log 条目**")
        if len(logs) == 0:
            st.info("暂无 log：可在上方新增。")
        for i, it in enumerate(list(logs)):
            if not isinstance(it, dict):
                continue
            c0, c1, c2, c3 = st.columns([3.2, 2.2, 1.2, 1.2])
            c0.markdown(f"component：**{it.get('component', '')}**")
            c1.markdown(f"level：**{it.get('level', '')}**")

            open_key = f"sim.log.open.{i}"
            if open_key not in st.session_state:
                st.session_state[open_key] = False

            if c2.button("编辑", key=f"sim.log.editbtn.{i}", use_container_width=True):
                st.session_state[open_key] = not st.session_state[open_key]
                st.rerun()
            if c3.button("删除", key=f"sim.log.del.{i}", use_container_width=True):
                logs.pop(i)
                sim["log"] = logs
                st.rerun()

            if st.session_state.get(open_key):
                ed = st.container(border=True)
                with ed:
                    e1, e2, e3 = st.columns([3.2, 2.2, 1.2])
                    it["component"] = e1.text_input("component", value=str(it.get("component", "")), key=f"sim.log.{i}.comp")
                    it["level"] = e2.selectbox(
                        "level",
                        ["LOG_LEVEL_ERROR", "LOG_LEVEL_WARN", "LOG_LEVEL_INFO", "LOG_LEVEL_DEBUG", "LOG_LEVEL_FUNCTION"],
                        index=[
                            "LOG_LEVEL_ERROR",
                            "LOG_LEVEL_WARN",
                            "LOG_LEVEL_INFO",
                            "LOG_LEVEL_DEBUG",
                            "LOG_LEVEL_FUNCTION",
                        ].index(it.get("level", "LOG_LEVEL_INFO"))
                        if it.get("level", "LOG_LEVEL_INFO") in
                        ["LOG_LEVEL_ERROR", "LOG_LEVEL_WARN", "LOG_LEVEL_INFO", "LOG_LEVEL_DEBUG", "LOG_LEVEL_FUNCTION"]
                        else 2,
                        key=f"sim.log.{i}.level",
                    )
                    if e3.button("关闭", key=f"sim.log.{i}.close", use_container_width=True):
                        st.session_state[open_key] = False
                        st.rerun()

            logs[i] = it
        sim["log"] = logs

    # ===== FlowMonitor =====
    st.markdown("#### FlowMonitor")
    sim.pop("enableFlowMonitor", None)
    times = sim.get("flowMonitorTimes", []) or []
    if not isinstance(times, list):
        times = []
    sim["flowMonitorTimes"] = times

    add_fm = st.container(border=True)
    with add_fm:
        t1, t2 = st.columns([4, 1.2])
        new_t = t1.text_input("新增 time", value="", placeholder="例如：1s / 5s / 10s", key="sim.fm.add.t")
        if t2.button("新增", key="sim.fm.add", disabled=(new_t.strip() == ""), use_container_width=True):
            times.append(new_t.strip())
            sim["flowMonitorTimes"] = times
            st.rerun()

    show_fm = st.container(border=True)
    with show_fm:
        st.markdown("**现有 flowMonitorTimes**")
        if len(times) == 0:
            st.info("暂无 flowMonitorTimes：可在上方新增。")
        for i, t in enumerate(list(times)):
            row = st.columns([4, 1.2])
            times[i] = row[0].text_input("time", value=str(t), key=f"sim.fm.{i}.t", label_visibility="collapsed")
            if row[1].button("删除", key=f"sim.fm.{i}.del", use_container_width=True):
                times.pop(i)
                sim["flowMonitorTimes"] = times
                st.rerun()
        sim["flowMonitorTimes"] = times

    data["simulator"] = sim

def render_io(data: Dict[str, Any]):
    st.markdown(
        """
**导出说明：**
- **unified.json**：一个大 JSON（用于本编辑器“统一编辑/统一保存”）。
- **split.zip**：解耦后的多文件（包含 config.json + nodes/links/... 等分文件），由 config.json 组合引用。
""".strip()
    )

    st.download_button(
        label="下载 unified.json",
        data=to_json_bytes(data),
        file_name="unified.json",
        mime="application/json",
        key="dl.unified",
        use_container_width=True,
    )

    # build zip
    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        config = {}
        for k, fname in DEFAULT_EXPORT_FILENAMES.items():
            obj = data.get(
                k,
                [] if k in ("nodes", "links", "ipv4Network", "ipv6Network", "ipv4RoutingProtocol", "ipv6RoutingProtocol", "mobility", "applications") else {},
            )
            zf.writestr(fname, to_json_bytes(obj))
            config[k] = fname
        zf.writestr("config.json", to_json_bytes(config))

    st.download_button(
        label="下载 split.zip",
        data=zbuf.getvalue(),
        file_name="split.zip",
        mime="application/zip",
        key="dl.split",
        use_container_width=True,
    )

    st.divider()
    st.caption("可选：写入本地目录（服务器侧路径）")
    out_dir = st.text_input("输出目录", value="out-json", key="io.outdir")
    if st.button("写入目录", key="io.write", use_container_width=True):
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        config = {}
        for k, fname in DEFAULT_EXPORT_FILENAMES.items():
            obj = data.get(
                k,
                [] if k in ("nodes", "links", "ipv4Network", "ipv6Network", "ipv4RoutingProtocol", "ipv6RoutingProtocol", "mobility", "applications") else {},
            )
            write_json(d / fname, obj)
            config[k] = fname
        write_json(d / "config.json", config)
        write_json(d / "unified.json", data)
        st.success(f"已写入：{str(d)}")

    st.divider()
    st.caption("可选：最终 schema 校验")
    schema_path = st.text_input("schema 文件", value="unified-schema-no-ref.json", key="io.schema.path")
    if st.button("校验", key="io.schema.validate", use_container_width=True):
        sp = Path(schema_path)
        if not sp.exists():
            st.error("schema 文件不存在")
        else:
            schema = load_json(sp)
            errs = validate_with_schema(data, schema)
            if len(errs) == 0:
                st.success("Valid")
            else:
                st.error("Invalid")
                st.write("\n".join(errs))


# ---------------------------
# Main
# ---------------------------
def main():
    st.set_page_config(page_title=APP_TITLE, layout="centered")
    dense_css()

    if "data" not in st.session_state:
        st.session_state.data = default_data()
    if "stage_idx" not in st.session_state:
        st.session_state.stage_idx = 0
    if "max_stage_reached" not in st.session_state:
        st.session_state.max_stage_reached = 0

    # dialog flags
    st.session_state.setdefault("open_link_dialog", False)
    st.session_state.setdefault("edit_link_id", None)
    st.session_state.setdefault("open_ipv4_dialog", False)
    st.session_state.setdefault("edit_ipv4_index", None)
    st.session_state.setdefault("open_ipv6_dialog", False)
    st.session_state.setdefault("edit_ipv6_index", None)
    st.session_state.setdefault("open_mob_dialog", False)
    st.session_state.setdefault("edit_mob_index", None)
    st.session_state.setdefault("open_app_dialog", False)
    st.session_state.setdefault("edit_app_index", None)
    st.session_state.setdefault("open_route_dialog", False)
    st.session_state.setdefault("edit_route_kind", None)
    st.session_state.setdefault("edit_route_index", None)
    st.session_state.setdefault("open_inet_dialog", False)
    st.session_state.setdefault("edit_inet_kind", None)

    render_stepper()

    st.title(APP_TITLE)

    data = st.session_state.data
    idx = current_stage()
    stage_key, stage_name = STAGES[idx]
    render_header(stage_name, idx)

    if stage_key == "nodes":
        render_nodes(data)
    elif stage_key == "links":
        render_links(data)
    elif stage_key == "internet":
        render_internet(data)
    elif stage_key == "ipv4Network":
        render_ipv4_network(data)
    elif stage_key == "ipv6Network":
        render_ipv6_network(data)
    elif stage_key == "ipv4RoutingProtocol":
        render_routing(data, "ipv4")
    elif stage_key == "ipv6RoutingProtocol":
        render_routing(data, "ipv6")
    elif stage_key == "mobility":
        render_mobility(data)
    elif stage_key == "applications":
        render_applications(data)
    elif stage_key == "simulator":
        render_simulator(data)
    elif stage_key == "io":
        render_io(data)

    # Nav
    st.divider()
    nav1, nav2, nav3 = st.columns([1.4, 1.4, 3])
    with nav1:
        if st.button("上一步", disabled=(idx == 0), key="nav.back", use_container_width=True):
            set_stage(prev_stage_idx(data, idx))
            st.rerun()
    with nav2:
        if st.button("下一步", disabled=(idx == len(STAGES) - 1), key="nav.next", use_container_width=True):
            errs = stage_validate(stage_key, data)
            if errs:
                st.error("无法进入下一步：")
                for e in errs:
                    st.write(f"- {e}")
            else:
                nxt = next_stage_idx(data, idx)
                set_stage(nxt)
                set_max_reached(nxt)
                st.rerun()
    with nav3:
        if st.button("重置全部", key="nav.reset", use_container_width=True):
            st.session_state.data = default_data()
            st.session_state.stage_idx = 0
            st.session_state.max_stage_reached = 0
            # clear dialogs
            st.session_state.open_link_dialog = False
            st.session_state.edit_link_id = None
            st.session_state.open_ipv4_dialog = False
            st.session_state.edit_ipv4_index = None
            st.session_state.open_ipv6_dialog = False
            st.session_state.edit_ipv6_index = None
            st.session_state.open_mob_dialog = False
            st.session_state.edit_mob_index = None
            st.session_state.open_app_dialog = False
            st.session_state.edit_app_index = None
            st.session_state.open_route_dialog = False
            st.session_state.edit_route_kind = None
            st.session_state.edit_route_index = None
            st.session_state.open_inet_dialog = False
            st.session_state.edit_inet_kind = None
            st.rerun()


if __name__ == "__main__":
    main()
