import {
  Activity,
  Bot,
  Check,
  Copy,
  Network,
  Radio,
  RefreshCw,
  Router,
  Send,
  Server,
  Wifi,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { adoptDevice, getFleetTopology, pushDeviceConfig, updateDevice } from "../api/client";
import type { ConfigTemplate, FleetTopology, TopologyNode } from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";

interface Props {
  templates: ConfigTemplate[];
  onFleetChanged: () => void;
}

const MCP_HTTP_URL = "http://localhost:8002/mcp";
const MCP_STDIO_CMD = "docker compose exec -T mcp python server.py --stdio";

const MCP_TOOL_GROUPS = [
  {
    group: "Hardware & Builder",
    tools: [
      "toh_search_hardware",
      "toh_get_device_details",
      "list_openwrt_versions_and_profiles",
      "list_role_presets",
      "resolve_package_plan",
      "generate_firmware_config",
      "build_firmware_image",
    ],
  },
  {
    group: "Verification (Tier 1 QEMU + Tier 2 HIL)",
    tools: [
      "run_qemu_verification",
      "hil_list_benches",
      "hil_run_hardware_verification",
      "hil_send_uart_command",
    ],
  },
  {
    group: "Fleet Controller & Topology",
    tools: [
      "controller_list_sites",
      "controller_list_devices",
      "controller_adopt_device",
      "controller_push_config",
      "controller_get_topology",
    ],
  },
];

function stateColor(state: string): { stroke: string; badge: string; dot: string } {
  if (state === "online" || state === "adopted") {
    return {
      stroke: "#10b981",
      badge: "bg-emerald-500/20 text-emerald-300",
      dot: "#34d399",
    };
  }
  if (state === "pending_adoption" || state === "adopting" || state === "provisioning") {
    return {
      stroke: "#f59e0b",
      badge: "bg-amber-500/20 text-amber-300",
      dot: "#fbbf24",
    };
  }
  if (state === "degraded" || state === "error") {
    return {
      stroke: "#f43f5e",
      badge: "bg-rose-500/20 text-rose-300",
      dot: "#fb7185",
    };
  }
  return {
    stroke: "#64748b",
    badge: "bg-slate-700 text-slate-300",
    dot: "#94a3b8",
  };
}

export function TopologyView({ templates, onFleetChanged }: Props) {
  const [siteFilter, setSiteFilter] = useState<string>("");
  const [topology, setTopology] = useState<FleetTopology | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const loadTopology = useCallback(() => {
    setLoading(true);
    getFleetTopology(siteFilter || undefined)
      .then((data) => {
        setTopology(data);
        if (selectedId && !data.nodes.some((n) => n.id === selectedId)) {
          setSelectedId(null);
        }
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [siteFilter, selectedId]);

  useEffect(() => {
    loadTopology();
    const timer = window.setInterval(loadTopology, 5000);
    return () => window.clearInterval(timer);
  }, [loadTopology]);

  function copyText(key: string, text: string) {
    void copyToClipboard(text).then((ok) => {
      if (ok) {
        setCopiedKey(key);
        window.setTimeout(() => setCopiedKey(null), 1500);
      }
    });
  }

  const nodes = topology?.nodes ?? [];
  const edges = topology?.edges ?? [];
  const gateways = nodes.filter((n) => n.tier === "gateway");
  const downstreams = nodes.filter((n) => n.tier === "downstream");

  const svgWidth = 860;
  const svgHeight = downstreams.length > 0 ? 410 : 280;
  const ctrlPos = { x: svgWidth / 2, y: 48 };

  const nodeCoords = new Map<string, { x: number; y: number }>();
  gateways.forEach((n, idx) => {
    const x = ((idx + 1) * svgWidth) / (gateways.length + 1);
    nodeCoords.set(n.id, { x, y: 175 });
  });
  downstreams.forEach((n, idx) => {
    const x = ((idx + 1) * svgWidth) / (downstreams.length + 1);
    nodeCoords.set(n.id, { x, y: gateways.length > 0 ? 320 : 190 });
  });

  const selectedNode: TopologyNode | null =
    nodes.find((n) => n.id === selectedId) ?? nodes[0] ?? null;

  const siteTemplates = selectedNode
    ? templates.filter((t) => t.site_id === selectedNode.site_id)
    : [];

  return (
    <div className="space-y-6">
      {/* Header & Summary */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-2">
            <Network className="h-5 w-5 text-indigo-400" />
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                UniFi-Style Fleet Network Topology
              </h2>
              <p className="text-[11px] text-slate-400">
                Live hierarchical map of adopted OpenWrt gateways, access points, and 802.11s mesh nodes.
              </p>
            </div>
          </div>

          {topology && (
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-medium text-emerald-300">
                Online: {topology.summary.online}
              </span>
              <span className="rounded-full bg-amber-500/15 px-2.5 py-0.5 font-medium text-amber-300">
                Pending: {topology.summary.pending_adoption}
              </span>
              {topology.summary.degraded > 0 && (
                <span className="rounded-full bg-rose-500/15 px-2.5 py-0.5 font-medium text-rose-300">
                  Degraded: {topology.summary.degraded}
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2">
          <select
            value={siteFilter}
            onChange={(e) => setSiteFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
          >
            <option value="">All Sites ({topology?.summary.total_sites ?? 0})</option>
            {(topology?.sites ?? []).map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={loadTopology}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-800"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {/* Interactive SVG Map + Inspector */}
      <div className="grid gap-4 xl:grid-cols-12">
        <div className="rounded-xl border border-slate-800 bg-slate-950/90 p-4 xl:col-span-8">
          {nodes.length === 0 ? (
            <div className="flex h-72 flex-col items-center justify-center gap-2 text-center text-xs text-slate-500">
              <Server className="h-8 w-8 text-slate-700" />
              <p className="font-medium text-slate-400">No fleet devices on the topology map yet.</p>
              <p className="max-w-md">
                Launch an adoption-enabled build via <strong>Router Web UI</strong> (which auto-informs{" "}
                <code className="text-indigo-300">http://10.0.2.2:8000</code>) or flash a physical router bound to a Site to see it appear live here.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <svg
                viewBox={`0 0 ${svgWidth} ${svgHeight}`}
                className="w-full min-w-[600px] select-none"
                role="img"
                aria-label="OpenWrt Fleet Network Topology"
              >
                {/* Edges from Controller to Gateways (or downstreams if no gateway) */}
                {(gateways.length > 0 ? gateways : downstreams).map((n) => {
                  const pos = nodeCoords.get(n.id);
                  if (!pos) return null;
                  return (
                    <line
                      key={`ctrl-${n.id}`}
                      x1={ctrlPos.x}
                      y1={ctrlPos.y + 24}
                      x2={pos.x}
                      y2={pos.y - 30}
                      stroke="#4f46e5"
                      strokeWidth={2}
                      strokeOpacity={0.55}
                    />
                  );
                })}

                {/* Device-to-Device Uplink Edges */}
                {edges.map((edge) => {
                  const src = nodeCoords.get(edge.source);
                  const dst = nodeCoords.get(edge.target);
                  if (!src || !dst) return null;
                  const isMesh = edge.link_type === "mesh";
                  return (
                    <g key={`${edge.source}-${edge.target}`}>
                      <line
                        x1={src.x}
                        y1={src.y + 30}
                        x2={dst.x}
                        y2={dst.y - 30}
                        stroke={isMesh ? "#f59e0b" : "#10b981"}
                        strokeWidth={2.2}
                        strokeDasharray={isMesh ? "6 4" : undefined}
                        strokeOpacity={0.8}
                      />
                      <text
                        x={(src.x + dst.x) / 2}
                        y={(src.y + dst.y) / 2}
                        textAnchor="middle"
                        fill={isMesh ? "#fcd34d" : "#6ee7b7"}
                        fontSize="10"
                        fontFamily="monospace"
                      >
                        {isMesh ? "802.11s mesh" : "wired"}
                      </text>
                    </g>
                  );
                })}

                {/* Controller Root Node */}
                <g transform={`translate(${ctrlPos.x}, ${ctrlPos.y})`}>
                  <rect
                    x={-110}
                    y={-22}
                    width={220}
                    height={44}
                    rx={12}
                    fill="#1e1b4b"
                    stroke="#6366f1"
                    strokeWidth={1.8}
                  />
                  <text
                    x={0}
                    y={-2}
                    textAnchor="middle"
                    fill="#e0e7ff"
                    fontSize="12"
                    fontWeight="700"
                  >
                    OpenWrt Forge Controller
                  </text>
                  <text
                    x={0}
                    y={13}
                    textAnchor="middle"
                    fill="#a5b4fc"
                    fontSize="10"
                    fontFamily="monospace"
                  >
                    /api/v1/agent/inform
                  </text>
                </g>

                {/* Fleet Device Nodes */}
                {nodes.map((node) => {
                  const pos = nodeCoords.get(node.id);
                  if (!pos) return null;
                  const colors = stateColor(node.adoption_state);
                  const isSelected = selectedNode?.id === node.id;
                  return (
                    <g
                      key={node.id}
                      transform={`translate(${pos.x}, ${pos.y})`}
                      onClick={() => setSelectedId(node.id)}
                      className="cursor-pointer"
                    >
                      <rect
                        x={-88}
                        y={-30}
                        width={176}
                        height={62}
                        rx={12}
                        fill={isSelected ? "#0f172a" : "#090d16"}
                        stroke={isSelected ? "#818cf8" : colors.stroke}
                        strokeWidth={isSelected ? 2.5 : 1.6}
                      />
                      <circle cx={-72} cy={-12} r={4.5} fill={colors.dot} />
                      <text
                        x={-60}
                        y={-8}
                        fill="#f1f5f9"
                        fontSize="11.5"
                        fontWeight="600"
                      >
                        {node.hostname.slice(0, 18)}
                      </text>
                      <text
                        x={-72}
                        y={8}
                        fill="#94a3b8"
                        fontSize="9.5"
                        fontFamily="monospace"
                      >
                        {node.role} • {node.ip_address ?? "no IP"}
                      </text>
                      <text
                        x={-72}
                        y={22}
                        fill="#64748b"
                        fontSize="9"
                        fontFamily="monospace"
                      >
                        v{node.config_version_applied}/v{node.config_version_desired} • {node.adoption_state}
                      </text>
                    </g>
                  );
                })}
              </svg>
            </div>
          )}
        </div>

        {/* Selected Device Inspector */}
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 xl:col-span-4">
          <h3 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-slate-400">
            <Activity className="h-3.5 w-3.5 text-indigo-400" />
            Node Inspector
          </h3>
          {!selectedNode ? (
            <p className="mt-4 text-xs text-slate-500">
              Select a device node on the topology map to inspect telemetry, template assignment, and push config.
            </p>
          ) : (
            <div className="mt-3 space-y-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  {selectedNode.role.includes("mesh") ? (
                    <Radio className="h-4 w-4 text-amber-400" />
                  ) : selectedNode.role.includes("ap") ? (
                    <Wifi className="h-4 w-4 text-sky-400" />
                  ) : (
                    <Router className="h-4 w-4 text-indigo-400" />
                  )}
                  <span className="text-sm font-semibold text-slate-100">
                    {selectedNode.hostname}
                  </span>
                </div>
                <span
                  className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${stateColor(selectedNode.adoption_state).badge}`}
                >
                  {selectedNode.adoption_state}
                </span>
              </div>

              <div className="space-y-1 rounded-lg bg-slate-950/80 p-3 font-mono text-[11px] text-slate-300">
                <div>MAC: {selectedNode.mac_address}</div>
                <div>IP: {selectedNode.ip_address ?? "unassigned"}</div>
                <div>Site: {selectedNode.site_name}</div>
                <div>Role: {selectedNode.role}</div>
                <div>OpenWrt: {selectedNode.openwrt_version}</div>
                <div>
                  Config Sync: v{selectedNode.config_version_applied} / v
                  {selectedNode.config_version_desired}
                </div>
                {typeof selectedNode.telemetry_json?.uptime_sec === "number" && (
                  <div>Uptime: {selectedNode.telemetry_json.uptime_sec}s</div>
                )}
                {typeof selectedNode.telemetry_json?.mem_available_kb === "number" && (
                  <div>
                    RAM Free: {Math.round(selectedNode.telemetry_json.mem_available_kb / 1024)} MB
                  </div>
                )}
              </div>

              <div>
                <label className="mb-1 block text-[11px] text-slate-400">
                  Assigned Config Template
                </label>
                <select
                  value={selectedNode.template_id ?? ""}
                  disabled={actionBusy}
                  onChange={async (e) => {
                    setActionBusy(true);
                    setActionError(null);
                    try {
                      await updateDevice(selectedNode.id, {
                        template_id: e.target.value || null,
                        clear_template: !e.target.value,
                      });
                      loadTopology();
                      onFleetChanged();
                    } catch (err) {
                      setActionError(
                        err instanceof Error ? err.message : "Failed to update template"
                      );
                    } finally {
                      setActionBusy(false);
                    }
                  }}
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                >
                  <option value="">(None — Device Defaults)</option>
                  {siteTemplates.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name} (v{t.version})
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex flex-wrap gap-2 pt-1">
                {selectedNode.adoption_state === "pending_adoption" && (
                  <button
                    type="button"
                    disabled={actionBusy}
                    onClick={async () => {
                      setActionBusy(true);
                      setActionError(null);
                      try {
                        await adoptDevice(selectedNode.id, {
                          template_id: selectedNode.template_id ?? undefined,
                        });
                        loadTopology();
                        onFleetChanged();
                      } catch (err) {
                        setActionError(
                          err instanceof Error ? err.message : "Failed to adopt node"
                        );
                      } finally {
                        setActionBusy(false);
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                  >
                    <Check className="h-3.5 w-3.5" /> Adopt Node
                  </button>
                )}
                <button
                  type="button"
                  disabled={actionBusy}
                  onClick={async () => {
                    setActionBusy(true);
                    setActionError(null);
                    try {
                      await pushDeviceConfig(selectedNode.id);
                      loadTopology();
                      onFleetChanged();
                    } catch (err) {
                      setActionError(
                        err instanceof Error ? err.message : "Failed to push config"
                      );
                    } finally {
                      setActionBusy(false);
                    }
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-500/40 bg-indigo-500/15 px-3 py-1.5 font-medium text-indigo-200 hover:bg-indigo-500/25 disabled:opacity-50"
                >
                  <Send className="h-3.5 w-3.5" /> Push Config
                </button>
              </div>
              {actionError && <p className="text-[11px] text-rose-400">{actionError}</p>}
            </div>
          )}
        </div>
      </div>

      {/* FastMCP AI Server Connection & Tool Catalog */}
      <div className="rounded-xl border border-indigo-500/30 bg-slate-900/70 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Bot className="h-5 w-5 text-indigo-400" />
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                OpenWrt Forge FastMCP Server (AI Automation Interface)
              </h2>
              <p className="text-xs text-slate-400">
                Connect Antigravity, Claude Desktop, Cursor, or custom automation agents over Streamable HTTP or local stdio to search ToH hardware, resolve conflicts, build firmware, verify in QEMU, and manage fleet devices.
              </p>
            </div>
          </div>
          <span className="rounded-full bg-emerald-500/20 px-2.5 py-1 font-mono text-[11px] font-medium text-emerald-300">
            16 Tools • 5 Resources
          </span>
        </div>

        <div className="mt-4 grid gap-3 md:grid-cols-2">
          <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs">
            <div className="text-[11px] font-medium text-slate-400">
              Streamable HTTP Endpoint (Docker `:8002`)
            </div>
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <code className="truncate font-mono text-indigo-300">{MCP_HTTP_URL}</code>
              <button
                type="button"
                onClick={() => copyText("http", MCP_HTTP_URL)}
                className="inline-flex shrink-0 items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
              >
                <Copy className="h-3 w-3" />
                {copiedKey === "http" ? "Copied" : "Copy"}
              </button>
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs">
            <div className="text-[11px] font-medium text-slate-400">
              Local stdio Command (IDE / Desktop MCP)
            </div>
            <div className="mt-1.5 flex items-center justify-between gap-2">
              <code className="truncate font-mono text-emerald-300">{MCP_STDIO_CMD}</code>
              <button
                type="button"
                onClick={() => copyText("stdio", MCP_STDIO_CMD)}
                className="inline-flex shrink-0 items-center gap-1 rounded bg-slate-800 px-2 py-1 text-[11px] text-slate-200 hover:bg-slate-700"
              >
                <Copy className="h-3 w-3" />
                {copiedKey === "stdio" ? "Copied" : "Copy"}
              </button>
            </div>
          </div>
        </div>

        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {MCP_TOOL_GROUPS.map((grp) => (
            <div
              key={grp.group}
              className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs"
            >
              <div className="mb-2 text-[11px] font-semibold text-slate-300">{grp.group}</div>
              <div className="flex flex-wrap gap-1.5">
                {grp.tools.map((t) => (
                  <span
                    key={t}
                    className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-indigo-200"
                  >
                    {t}
                  </span>
                ))}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
