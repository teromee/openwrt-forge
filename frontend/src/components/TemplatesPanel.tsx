import { FileCode2, Pencil, Plus, Save, Trash2, X } from "lucide-react";
import { useState } from "react";
import { createTemplate, deleteTemplate, updateTemplate } from "../api/client";
import { WIFI_SECURITY_OPTIONS, type ConfigTemplate, type Site } from "../types/forge";

interface Props {
  sites: Site[];
  templates: ConfigTemplate[];
  onRefresh: () => void;
}

const ROLE_OPTIONS = [
  { value: "router", label: "Router (Gateway)" },
  { value: "dumb_ap", label: "Dumb Wireless AP" },
  { value: "smart_ap", label: "Smart Wireless AP" },
  { value: "mesh_node", label: "Mesh Node" },
  { value: "mesh_router", label: "Mesh Router" },
];

export function TemplatesPanel({ sites, templates, onRefresh }: Props) {
  const [siteId, setSiteId] = useState(sites[0]?.id ?? "");
  const [name, setName] = useState("");
  const [role, setRole] = useState("smart_ap");
  const [lanProto, setLanProto] = useState("dhcp");
  const [lanIp, setLanIp] = useState("192.168.1.2");
  const [ssid, setSsid] = useState("OpenWrt-Forge-Fleet");
  const [encryption, setEncryption] = useState("sae-mixed");
  const [wifiKey, setWifiKey] = useState("");
  const [meshId, setMeshId] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editSsid, setEditSsid] = useState("");
  const [editLanIp, setEditLanIp] = useState("");

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    const effectiveSiteId = siteId || sites[0]?.id;
    if (!effectiveSiteId || !name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      await createTemplate({
        site_id: effectiveSiteId,
        name: name.trim(),
        role,
        network_schema_json: {
          lan_proto: lanProto,
          lan_ip: lanProto === "static" ? lanIp.trim() : "",
          lan_netmask: "255.255.255.0",
        },
        wireless_schema_json: {
          radio: "radio0",
          ssid: ssid.trim(),
          encryption,
          key: encryption === "none" ? "" : wifiKey,
          fast_roaming: true,
        },
        mesh_schema_json: meshId.trim() ? { radio: "radio1", mesh_id: meshId.trim() } : {},
      });
      setName("");
      setWifiKey("");
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create template");
    } finally {
      setSaving(false);
    }
  }

  function startEdit(tpl: ConfigTemplate) {
    setEditingId(tpl.id);
    setEditName(tpl.name);
    setEditSsid(String(tpl.wireless_schema_json?.ssid ?? ""));
    setEditLanIp(String(tpl.network_schema_json?.lan_ip ?? ""));
  }

  async function handleSaveEdit(tpl: ConfigTemplate) {
    setError(null);
    try {
      await updateTemplate(tpl.id, {
        name: editName.trim() || tpl.name,
        network_schema_json: {
          ...tpl.network_schema_json,
          ...(editLanIp.trim() ? { lan_ip: editLanIp.trim() } : {}),
        },
        wireless_schema_json: {
          ...tpl.wireless_schema_json,
          ssid: editSsid.trim(),
        },
      });
      setEditingId(null);
      onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update template");
    }
  }

  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <h2 className="text-base font-semibold text-slate-100">Create UCI Config Template</h2>
        <p className="mt-1 text-xs text-slate-400">
          Reusable role blueprints assigned to adopted devices. Updating a template automatically increments its revision and queues a safe UCI push (with 45s auto-rollback) on every assigned node.
        </p>

        {sites.length === 0 ? (
          <div className="mt-4 rounded-lg border border-dashed border-slate-800 p-4 text-xs text-slate-500">
            Create a Fleet Site first before creating site-scoped Config Templates.
          </div>
        ) : (
          <form onSubmit={handleCreate} className="mt-4 grid gap-3 md:grid-cols-3">
            <select
              value={siteId || sites[0]?.id || ""}
              onChange={(e) => setSiteId(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              {sites.map((s) => (
                <option key={s.id} value={s.id}>
                  Site: {s.name}
                </option>
              ))}
            </select>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Template name (e.g. Office Smart APs)"
              required
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
            <select
              value={role}
              onChange={(e) => setRole(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              {ROLE_OPTIONS.map((r) => (
                <option key={r.value} value={r.value}>
                  {r.label}
                </option>
              ))}
            </select>
            <select
              value={lanProto}
              onChange={(e) => setLanProto(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              <option value="dhcp">LAN: DHCP Client</option>
              <option value="static">LAN: Static IP</option>
            </select>
            <input
              value={lanIp}
              disabled={lanProto !== "static"}
              onChange={(e) => setLanIp(e.target.value)}
              placeholder="Static LAN IP (e.g. 192.168.1.2)"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 disabled:opacity-40"
            />
            <input
              value={ssid}
              onChange={(e) => setSsid(e.target.value)}
              placeholder="Wi-Fi SSID"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            />
            <select
              value={encryption}
              onChange={(e) => setEncryption(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100"
            >
              {WIFI_SECURITY_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
            <input
              value={wifiKey}
              disabled={encryption === "none"}
              onChange={(e) => setWifiKey(e.target.value)}
              placeholder="Wi-Fi Passphrase (optional)"
              className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 disabled:opacity-40"
            />
            <div className="flex gap-2">
              <input
                value={meshId}
                onChange={(e) => setMeshId(e.target.value)}
                placeholder="Mesh ID (optional)"
                className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100"
              />
              <button
                type="submit"
                disabled={saving}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
              >
                <Plus className="h-3.5 w-3.5" />
                {saving ? "Saving..." : "Create"}
              </button>
            </div>
          </form>
        )}
        {error && <p className="mt-3 text-xs text-rose-400">{error}</p>}
      </div>

      <div className="grid gap-3 md:grid-cols-2">
        {templates.map((tpl) => {
          const siteName = sites.find((s) => s.id === tpl.site_id)?.name ?? "Site";
          const isEditing = editingId === tpl.id;
          return (
            <div
              key={tpl.id}
              className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs"
            >
              {isEditing ? (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-indigo-300">
                      Edit Template (will bump to v{tpl.version + 1})
                    </span>
                    <button
                      type="button"
                      onClick={() => setEditingId(null)}
                      className="text-slate-400 hover:text-slate-200"
                    >
                      <X className="h-4 w-4" />
                    </button>
                  </div>
                  <div className="grid gap-2 md:grid-cols-2">
                    <input
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      placeholder="Template Name"
                      className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                    />
                    <input
                      value={editSsid}
                      onChange={(e) => setEditSsid(e.target.value)}
                      placeholder="Wi-Fi SSID"
                      className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100"
                    />
                    <input
                      value={editLanIp}
                      onChange={(e) => setEditLanIp(e.target.value)}
                      placeholder="LAN IP (optional)"
                      className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                    />
                  </div>
                  <div className="flex justify-end">
                    <button
                      type="button"
                      onClick={() => handleSaveEdit(tpl)}
                      className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 font-medium text-white hover:bg-indigo-500"
                    >
                      <Save className="h-3.5 w-3.5" /> Save &amp; Bump Revision
                    </button>
                  </div>
                </div>
              ) : (
                <div className="space-y-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <FileCode2 className="h-4 w-4 text-indigo-400" />
                      <span className="text-sm font-semibold text-slate-100">{tpl.name}</span>
                      <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                        v{tpl.version}
                      </span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                        {tpl.role}
                      </span>
                    </div>
                    <div className="flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => startEdit(tpl)}
                        className="rounded p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                        title="Edit template"
                      >
                        <Pencil className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          setError(null);
                          try {
                            await deleteTemplate(tpl.id);
                            onRefresh();
                          } catch (err) {
                            setError(
                              err instanceof Error ? err.message : "Failed to delete template"
                            );
                          }
                        }}
                        className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                        title="Delete template"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                  <div className="font-mono text-[11px] text-slate-400">
                    Site: {siteName} • Assigned Devices: {tpl.assigned_device_count}
                  </div>
                  <div className="flex flex-wrap gap-2 text-[11px] text-slate-300">
                    {Boolean(tpl.wireless_schema_json?.ssid) && (
                      <span className="rounded bg-slate-950 px-2 py-0.5">
                        SSID: {String(tpl.wireless_schema_json.ssid)}
                      </span>
                    )}
                    {Boolean(tpl.network_schema_json?.lan_proto) && (
                      <span className="rounded bg-slate-950 px-2 py-0.5 font-mono">
                        LAN: {String(tpl.network_schema_json.lan_proto)}
                        {tpl.network_schema_json.lan_ip
                          ? ` (${String(tpl.network_schema_json.lan_ip)})`
                          : ""}
                      </span>
                    )}
                    {Boolean(tpl.mesh_schema_json?.mesh_id) && (
                      <span className="rounded bg-amber-500/15 px-2 py-0.5 font-mono text-amber-200">
                        Mesh: {String(tpl.mesh_schema_json.mesh_id)}
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>
          );
        })}
        {templates.length === 0 && (
          <div className="col-span-2 rounded-xl border border-dashed border-slate-800 p-8 text-center text-xs text-slate-500">
            No Config Templates yet. Create a reusable role template above to push consistent UCI updates across your fleet.
          </div>
        )}
      </div>
    </div>
  );
}
