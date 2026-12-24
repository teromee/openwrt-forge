import {
  AlertTriangle,
  Cable,
  CheckCircle2,
  Copy,
  Cpu,
  Play,
  Plus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  Wifi,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import {
  createHilBench,
  deleteHilBench,
  getHilBridgeStatus,
  listHilBenches,
  listHilPresets,
  listHilRuns,
  sendHilUartCommand,
  startHilVerify,
} from "../api/client";
import type {
  FirmwareBuild,
  HilBench,
  HilBootloaderType,
  HilBridgeStatus,
  HilPowerControlType,
  HilRun,
  HilSocPreset,
  HilUartCommandResponse,
} from "../types/forge";
import { copyToClipboard } from "../utils/clipboard";
import { HilConsoleModal } from "./HilConsoleModal";

interface Props {
  builds: FirmwareBuild[];
  onChanged?: () => void;
}

const SAFE_DIAGNOSTIC_PRESETS: { label: string; cmd: string }[] = [
  { label: "MTD / Partitions", cmd: "cat /proc/mtd 2>/dev/null; cat /proc/partitions 2>/dev/null" },
  { label: "Flash / Storage dmesg", cmd: "dmesg | grep -iE 'spi-nand|spi-nor|nand|mmc|emmc|flash' | head -n 20" },
  { label: "Wi-Fi Radios", cmd: "iw dev" },
  { label: "Network / Switch", cmd: "ip link show && ip -4 addr show" },
  { label: "OpenWrt Release", cmd: "cat /etc/openwrt_release" },
];

const FALLBACK_SOC_PRESETS: HilSocPreset[] = [
  {
    id: "cudy_wr3000s_v1",
    label: "MediaTek Filogic (Cudy WR3000S v1)",
    soc_family: "MediaTek MT7981 / Filogic",
    hardware_target: "mediatek/filogic",
    hardware_profile: "cudy_wr3000s-v1",
    board_model: "Cudy WR3000S v1",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x46000000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "Auto-selects MediaTek U-Boot console menu and detects late-2025 F50L1G41LC SPI-NAND.",
  },
  {
    id: "mediatek_mt7621",
    label: "MediaTek MT7621 / Ramips",
    soc_family: "MediaTek MT7621 (MIPS)",
    hardware_target: "ramips/mt7621",
    hardware_profile: "xiaomi_mi-router-4a-gigabit",
    board_model: "MT7621 Router",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x80a00000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "MIPS MT7621 U-Boot (some boards use 57600 baud or menu option 4 for CLI).",
  },
  {
    id: "qualcomm_ipq",
    label: "Qualcomm IPQ60xx / IPQ807x / IPQ50xx",
    soc_family: "Qualcomm Qualcommax (ARM64)",
    hardware_target: "qualcommax/ipq807x",
    hardware_profile: "xiaomi_ax3600",
    board_model: "Qualcomm IPQ Router",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x44000000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\n",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "Qualcomm IPQ U-Boot prompt (e.g. IPQ807x# / (IPQ6018) #). For IPQ40xx try 0x84000000.",
  },
  {
    id: "qualcomm_ath79",
    label: "Qualcomm Atheros ATH79 (MIPS)",
    soc_family: "Qualcomm Atheros ATH79",
    hardware_target: "ath79/generic",
    hardware_profile: "tplink_archer-c7-v5",
    board_model: "ATH79 Router",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x80060000",
    boot_command: "bootm",
    uboot_interrupt_key: "tpl\\n",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "Supports ath>/ar7240>/hornet>/ap147> U-Boot prompts; TP-Link boards often interrupt on 'tpl'.",
  },
  {
    id: "rockchip_armv8",
    label: "Rockchip ARMv8 (RK3568 / RK3588)",
    soc_family: "Rockchip ARMv8 (eMMC/SD)",
    hardware_target: "rockchip/armv8",
    hardware_profile: "friendlyarm_nanopi-r4s",
    board_model: "Rockchip SBC / Router",
    bootloader_type: "uboot",
    baud_rate: 1500000,
    uboot_load_addr: "0x02080000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: false,
    notes: "Uses 1,500,000 baud UART and inspects /proc/partitions for eMMC/SD storage.",
  },
  {
    id: "realtek_switch",
    label: "Realtek Managed Switch (RTL838x / RTL93xx)",
    soc_family: "Realtek MIPS Switch",
    hardware_target: "realtek/rtl838x",
    hardware_profile: "zyxel_gs1900-8",
    board_model: "Realtek Managed Switch",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x81000000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: false,
    notes: "Wired-only managed switch preset (skips Wi-Fi radio check by default).",
  },
  {
    id: "broadcom_cfe",
    label: "Broadcom BCM4908 / BMIPS (CFE)",
    soc_family: "Broadcom CFE Bootloader",
    hardware_target: "bcm4908/generic",
    hardware_profile: "asus_gt-ac5300",
    board_model: "Broadcom CFE Router",
    bootloader_type: "cfe",
    baud_rate: 115200,
    uboot_load_addr: "0x01000000",
    boot_command: "boot -elf",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "Interrupts CFE with Ctrl-C and boots RAM-only ELF image via 'ifconfig eth0' + 'boot -elf'.",
  },
  {
    id: "generic_uboot",
    label: "Generic OpenWrt U-Boot (Any SoC)",
    soc_family: "Any U-Boot / Custom SoC",
    hardware_target: "mediatek/filogic",
    hardware_profile: "generic",
    board_model: "Custom OpenWrt Board",
    bootloader_type: "uboot",
    baud_rate: 115200,
    uboot_load_addr: "0x46000000",
    boot_command: "bootm",
    uboot_interrupt_key: "\\x03",
    uboot_prompt_regex: "",
    default_wifi_check: true,
    notes: "Customize target, profile, baud rate, load address, prompt regex, or boot command for any board.",
  },
];

export function HilPanel({ builds, onChanged }: Props) {
  const [bridge, setBridge] = useState<HilBridgeStatus | null>(null);
  const [presets, setPresets] = useState<HilSocPreset[]>(FALLBACK_SOC_PRESETS);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("cudy_wr3000s_v1");
  const [benches, setBenches] = useState<HilBench[]>([]);
  const [runs, setRuns] = useState<HilRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);

  // Register bench form (SoC-agnostic with quick presets)
  const [name, setName] = useState("Cudy WR3000S v1 Lab Bench");
  const [boardModel, setBoardModel] = useState("Cudy WR3000S v1");
  const [hardwareTarget, setHardwareTarget] = useState("mediatek/filogic");
  const [hardwareProfile, setHardwareProfile] = useState("cudy_wr3000s-v1");
  const [serialPort, setSerialPort] = useState("/dev/ttyUSB0");
  const [baudRate, setBaudRate] = useState(115200);
  const [tftpBindIp, setTftpBindIp] = useState("192.168.1.88");
  const [dutIp, setDutIp] = useState("192.168.1.1");
  const [ubootLoadAddr, setUbootLoadAddr] = useState("0x46000000");
  const [bootloaderType, setBootloaderType] = useState<HilBootloaderType>("uboot");
  const [bootCommand, setBootCommand] = useState("bootm");
  const [interruptKey, setInterruptKey] = useState("\\x03");
  const [promptRegex, setPromptRegex] = useState("");
  const [customBootCommands, setCustomBootCommands] = useState("");
  const [powerControlType, setPowerControlType] = useState<HilPowerControlType>("manual");
  const [powerHost, setPowerHost] = useState("");
  const [creating, setCreating] = useState(false);

  // Per-bench launch & UART diagnostic state
  const [selectedBuildByBench, setSelectedBuildByBench] = useState<Record<string, string>>({});
  const [wifiCheckByBench, setWifiCheckByBench] = useState<Record<string, boolean>>({});
  const [launchingBenchId, setLaunchingBenchId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [uartBenchId, setUartBenchId] = useState<string>("");
  const [uartCmd, setUartCmd] = useState("cat /proc/mtd");
  const [uartRunning, setUartRunning] = useState(false);
  const [uartResult, setUartResult] = useState<HilUartCommandResponse | null>(null);

  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [copiedCmd, setCopiedCmd] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [br, bs, rs, ps] = await Promise.all([
        getHilBridgeStatus(),
        listHilBenches(),
        listHilRuns({ limit: 25 }),
        listHilPresets().catch(() => FALLBACK_SOC_PRESETS),
      ]);
      setBridge(br);
      setBenches(bs);
      setRuns(rs);
      if (ps.length > 0) setPresets(ps);
      if (bs.length > 0 && !uartBenchId) {
        setUartBenchId(bs[0].id);
      }
      if (br.serial_ports.length > 0 && serialPort === "/dev/ttyUSB0") {
        const preferred = br.serial_ports.find((p) => p.recommended) ?? br.serial_ports[0];
        setSerialPort(preferred.by_id_path || preferred.device);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load HIL bench data.");
    } finally {
      setLoading(false);
    }
  }, [serialPort, uartBenchId]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  function applySocPreset(presetId: string) {
    setSelectedPresetId(presetId);
    const preset = presets.find((p) => p.id === presetId);
    if (!preset) return;
    setName(`${preset.board_model} Lab Bench`);
    setBoardModel(preset.board_model);
    setHardwareTarget(preset.hardware_target);
    setHardwareProfile(preset.hardware_profile);
    setBaudRate(preset.baud_rate);
    setTftpBindIp("192.168.1.88");
    setDutIp("192.168.1.1");
    setUbootLoadAddr(preset.uboot_load_addr);
    setBootloaderType(preset.bootloader_type);
    setBootCommand(preset.boot_command);
    setInterruptKey(preset.uboot_interrupt_key);
    setPromptRegex(preset.uboot_prompt_regex);
    setCustomBootCommands("");
    setPowerControlType("manual");
    setNoticeMsg(`Loaded ${preset.label} (${preset.soc_family}) defaults. ${preset.notes}`);
  }

  async function handleCreateBench(e: React.FormEvent) {
    e.preventDefault();
    setCreating(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const cfg: Record<string, unknown> = {
        dut_ip: dutIp.trim() || "192.168.1.1",
        bootloader_type: bootloaderType,
        boot_command: bootCommand.trim() || (bootloaderType === "cfe" ? "boot -elf" : "bootm"),
        uboot_interrupt_key: interruptKey.trim() || "\\x03",
      };
      if (promptRegex.trim()) {
        cfg.uboot_prompt_regex = promptRegex.trim();
      }
      if (bootloaderType === "custom" && customBootCommands.trim()) {
        cfg.custom_boot_commands = customBootCommands
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean);
      }
      if (powerHost.trim() && (powerControlType === "tasmota_http" || powerControlType === "shelly_http")) {
        cfg.host = powerHost.trim();
      }
      const created = await createHilBench({
        name: name.trim(),
        board_model: boardModel.trim(),
        hardware_target: hardwareTarget.trim(),
        hardware_profile: hardwareProfile.trim(),
        serial_port: serialPort.trim(),
        baud_rate: Number(baudRate) || 115200,
        tftp_bind_ip: tftpBindIp.trim(),
        uboot_load_addr: ubootLoadAddr.trim(),
        power_control_type: powerControlType,
        power_control_config_json: cfg,
      });
      setUartBenchId(created.id);
      setNoticeMsg(
        `Registered HIL bench "${created.name}" (${bootloaderType.toUpperCase()} • ${created.serial_port} @ ${created.baud_rate}).`
      );
      await refresh();
      onChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to register HIL bench.");
    } finally {
      setCreating(false);
    }
  }

  async function handleDeleteBench(benchId: string) {
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      await deleteHilBench(benchId);
      setConfirmDeleteId(null);
      if (uartBenchId === benchId) setUartBenchId("");
      await refresh();
      onChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to delete HIL bench.");
    }
  }

  async function handleStartHilRun(bench: HilBench) {
    const buildId = selectedBuildByBench[bench.id] || builds[0]?.id;
    if (!buildId) {
      setErrorMsg("Create a firmware build first before running a RAM-only HIL verification.");
      return;
    }
    setLaunchingBenchId(bench.id);
    setErrorMsg(null);
    try {
      const run = await startHilVerify(buildId, {
        bench_id: bench.id,
        boot_mode: "initramfs_ram_only",
        run_wifi_checks: wifiCheckByBench[bench.id] ?? true,
      });
      setActiveRunId(run.id);
      await refresh();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to start HIL verification run.");
    } finally {
      setLaunchingBenchId(null);
    }
  }

  async function handleSendUartCommand(e: React.FormEvent) {
    e.preventDefault();
    if (!uartBenchId || !uartCmd.trim()) return;
    setUartRunning(true);
    setErrorMsg(null);
    try {
      const res = await sendHilUartCommand(uartBenchId, uartCmd.trim());
      setUartResult(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to send UART command.");
    } finally {
      setUartRunning(false);
    }
  }

  const benchMap = new Map(benches.map((b) => [b.id, b]));
  const activeRunBenchName = activeRunId
    ? benchMap.get(runs.find((r) => r.id === activeRunId)?.bench_id ?? "")?.name
    : undefined;

  return (
    <div className="space-y-6">
      {/* SoC-Agnostic Hardware Safety Callout */}
      <div className="rounded-2xl border border-amber-500/40 bg-amber-950/25 p-4 text-xs text-amber-100">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-semibold text-amber-200">
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
            SoC-Agnostic Unbrickable RAM-Only UART / TFTP HIL Mode
          </div>
          <span className="rounded-full bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[10px] text-emerald-300">
            boot_mode = initramfs_ram_only
          </span>
        </div>
        <ul className="mt-2 grid gap-1.5 text-[11px] text-amber-100/90 md:grid-cols-3">
          <li>
            • <strong className="text-amber-200">Match Logic Level (NO VCC):</strong> Connect TX, RX, and GND only (typically 3.3V TTL; 115200 or 1500000 baud for Rockchip). Leave VCC disconnected.
          </li>
          <li>
            • <strong className="text-amber-200">Zero Flash Writes:</strong> Works with U-Boot, Broadcom CFE, RedBoot, or custom RAM-only templates; flash/MTD/eMMC writes are blocked.
          </li>
          <li>
            • <strong className="text-amber-200">Host TFTP Static IP:</strong> Set host Ethernet NIC to your bench TFTP IP (e.g. <span className="font-mono">192.168.1.88/24</span>) and allow UDP port <span className="font-mono">69</span>.
          </li>
        </ul>
      </div>

      {/* Host hil-bridge Status Card */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <Cable className="h-4 w-4 text-indigo-400" />
              <h2 className="text-base font-semibold text-slate-100">
                Host UART / TFTP Bridge Status
              </h2>
              <span
                className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                  bridge?.online
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-amber-500/15 text-amber-300"
                }`}
              >
                {bridge?.online ? (
                  <CheckCircle2 className="h-3 w-3" />
                ) : (
                  <AlertTriangle className="h-3 w-3" />
                )}
                {bridge?.online ? "Bridge Online" : "Bridge Offline (Run on Host)"}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-400">
              Endpoint: <span className="font-mono text-slate-300">{bridge?.bridge_url ?? "http://host.docker.internal:8003"}</span>
              {bridge?.serial_ports?.length
                ? ` • ${bridge.serial_ports.length} USB-to-TTL serial port(s) detected`
                : " • No USB-to-TTL serial ports reported yet"}
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={async () => {
                await copyToClipboard("cd hil-bridge && pip install -e . && python bridge.py");
                setCopiedCmd(true);
                window.setTimeout(() => setCopiedCmd(false), 1500);
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-[11px] text-slate-300 hover:bg-slate-800"
            >
              <Copy className="h-3.5 w-3.5" />
              {copiedCmd ? "Copied Launch Cmd" : "Copy Host Launch Cmd"}
            </button>
            <button
              type="button"
              onClick={refresh}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Scan Ports
            </button>
          </div>
        </div>

        {bridge?.serial_ports && bridge.serial_ports.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {bridge.serial_ports.map((p) => {
              const targetPath = p.by_id_path || p.device;
              const isSelected = serialPort === p.device || (Boolean(p.by_id_path) && serialPort === p.by_id_path);
              return (
                <button
                  key={p.device}
                  type="button"
                  onClick={() => setSerialPort(targetPath)}
                  title={p.by_id_path ? `Stable path: ${p.by_id_path}` : p.hwid || p.device}
                  className={`inline-flex flex-wrap items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition ${
                    isSelected
                      ? "border-indigo-500 bg-indigo-600/20 text-indigo-200"
                      : "border-slate-700 bg-slate-950 text-slate-300 hover:border-slate-600"
                  }`}
                >
                  <span className="font-mono font-semibold">{p.device}</span>
                  {p.chipset ? (
                    <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
                      {p.chipset}
                    </span>
                  ) : p.description ? (
                    <span className="text-slate-400">({p.description})</span>
                  ) : null}
                  {p.vid_pid ? (
                    <span className="font-mono text-[10px] text-slate-400">{p.vid_pid}</span>
                  ) : null}
                </button>
              );
            })}
          </div>
        )}
      </section>

      {errorMsg && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-xs text-rose-200">
          <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span>{errorMsg}</span>
        </div>
      )}

      {noticeMsg && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-950/30 px-4 py-3 text-xs text-emerald-200">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
          <span>{noticeMsg}</span>
        </div>
      )}

      {/* Two-Column: Register Bench + Registered Benches */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Register Form */}
        <form
          onSubmit={handleCreateBench}
          className="space-y-3 rounded-2xl border border-slate-800 bg-slate-900/50 p-5 lg:col-span-5"
        >
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-slate-100">Register Physical HIL Bench</h3>
            <span className="rounded bg-indigo-500/15 px-2 py-0.5 text-[10px] font-medium text-indigo-300">
              Any OpenWrt SoC
            </span>
          </div>

          <label className="block text-xs text-slate-300">
            SoC / Bootloader Preset
            <select
              aria-label="SoC / Bootloader Preset"
              value={selectedPresetId}
              onChange={(e) => applySocPreset(e.target.value)}
              className="mt-1 w-full rounded-lg border border-indigo-500/40 bg-slate-950 px-2.5 py-1.5 text-xs text-indigo-100 focus:border-indigo-400 focus:outline-none"
            >
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label} — {p.bootloader_type.toUpperCase()} ({p.baud_rate})
                </option>
              ))}
            </select>
          </label>

          <label className="block text-xs text-slate-300">
            Bench Name
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          <div className="grid grid-cols-2 gap-2.5">
            <label className="block text-xs text-slate-300">
              Board Model
              <input
                type="text"
                required
                value={boardModel}
                onChange={(e) => setBoardModel(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              OpenWrt Target
              <input
                type="text"
                required
                value={hardwareTarget}
                onChange={(e) => setHardwareTarget(e.target.value)}
                placeholder="e.g. qualcommax/ipq807x"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>

          <div className="grid grid-cols-2 gap-2.5">
            <label className="block text-xs text-slate-300">
              ASU Profile ID
              <input
                type="text"
                required
                value={hardwareProfile}
                onChange={(e) => setHardwareProfile(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              Serial Port (USB-TTL)
              <input
                type="text"
                required
                value={serialPort}
                onChange={(e) => setSerialPort(e.target.value)}
                placeholder="COM3 or /dev/ttyUSB0"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>

          <div className="grid grid-cols-3 gap-2.5">
            <label className="block text-xs text-slate-300">
              Baud Rate
              <input
                type="number"
                min={9600}
                max={3000000}
                value={baudRate}
                onChange={(e) => setBaudRate(Number(e.target.value))}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              Host TFTP IP
              <input
                type="text"
                required
                value={tftpBindIp}
                onChange={(e) => setTftpBindIp(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              Load Addr
              <input
                type="text"
                required
                value={ubootLoadAddr}
                onChange={(e) => setUbootLoadAddr(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>

          {/* SoC-Agnostic Bootloader Protocol Settings */}
          <div className="grid grid-cols-3 gap-2.5">
            <label className="block text-xs text-slate-300">
              Bootloader
              <select
                aria-label="Bootloader Type"
                value={bootloaderType}
                onChange={(e) => {
                  const next = e.target.value as HilBootloaderType;
                  setBootloaderType(next);
                  if (next === "cfe" && bootCommand === "bootm") setBootCommand("boot -elf");
                  if (next === "uboot" && bootCommand.startsWith("boot ")) setBootCommand("bootm");
                }}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="uboot">U-Boot</option>
                <option value="cfe">Broadcom CFE</option>
                <option value="redboot">RedBoot</option>
                <option value="custom">Custom Template</option>
              </select>
            </label>
            <label className="block text-xs text-slate-300">
              Boot Cmd
              <input
                type="text"
                value={bootCommand}
                onChange={(e) => setBootCommand(e.target.value)}
                placeholder="bootm / booti / boot -elf"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              Interrupt Key
              <input
                type="text"
                value={interruptKey}
                onChange={(e) => setInterruptKey(e.target.value)}
                placeholder="\x03 or tpl\n"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          </div>

          <label className="block text-xs text-slate-300">
            Prompt Regex (Optional — auto-detects MediaTek/Qualcomm/Rockchip/Realtek/CFE/RedBoot)
            <input
              type="text"
              value={promptRegex}
              onChange={(e) => setPromptRegex(e.target.value)}
              placeholder="Leave blank for auto, e.g. (IPQ807x|=>)[>#]\s*$"
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
            />
          </label>

          {bootloaderType === "custom" && (
            <label className="block text-xs text-slate-300">
              Custom RAM-Only Boot Commands (1 per line; placeholders: {"{dut_ip}"}, {"{server_ip}"}, {"{load_addr}"}, {"{filename}"})
              <textarea
                rows={4}
                value={customBootCommands}
                onChange={(e) => setCustomBootCommands(e.target.value)}
                placeholder={"setenv ipaddr {dut_ip}\nsetenv serverip {server_ip}\ntftpboot {load_addr} {filename}\nbootm {load_addr}"}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          )}

          <div className="grid grid-cols-2 gap-2.5">
            <label className="block text-xs text-slate-300">
              Target Boot IP (DUT)
              <input
                type="text"
                value={dutIp}
                onChange={(e) => setDutIp(e.target.value)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
            <label className="block text-xs text-slate-300">
              Power Control
              <select
                value={powerControlType}
                onChange={(e) => setPowerControlType(e.target.value as HilPowerControlType)}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="manual">Manual Power Cycle</option>
                <option value="tasmota_http">Tasmota HTTP Smart Plug</option>
                <option value="shelly_http">Shelly HTTP Relay</option>
                <option value="usb_relay">USB Relay</option>
              </select>
            </label>
          </div>

          {(powerControlType === "tasmota_http" || powerControlType === "shelly_http") && (
            <label className="block text-xs text-slate-300">
              Smart Plug Host / IP
              <input
                type="text"
                value={powerHost}
                onChange={(e) => setPowerHost(e.target.value)}
                placeholder="192.168.1.55"
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
              />
            </label>
          )}

          <button
            type="submit"
            disabled={creating}
            className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            <Plus className="h-3.5 w-3.5" />
            {creating ? "Registering..." : "Register HIL Bench"}
          </button>
        </form>

        {/* Registered Benches List */}
        <div className="space-y-3 lg:col-span-7">
          <h3 className="text-sm font-semibold text-slate-100">
            Registered Hardware Benches ({benches.length})
          </h3>
          {benches.length === 0 ? (
            <div className="rounded-2xl border border-dashed border-slate-800 bg-slate-900/30 p-8 text-center text-xs text-slate-400">
              No physical HIL benches registered yet. Pick any <span className="font-semibold text-slate-200">SoC / Bootloader Preset</span> (MediaTek, Qualcomm, Rockchip, Realtek, Broadcom CFE, or Generic) and register your USB-to-TTL bench on the left.
            </div>
          ) : (
            benches.map((bench) => {
              const selectedBuildId = selectedBuildByBench[bench.id] ?? builds[0]?.id ?? "";
              const runWifi = wifiCheckByBench[bench.id] ?? true;
              const benchBootloader = String(
                bench.power_control_config_json?.bootloader_type || "uboot"
              ).toUpperCase();
              const benchBootCmd = String(
                bench.power_control_config_json?.boot_command || "bootm"
              );
              return (
                <div
                  key={bench.id}
                  className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Cpu className="h-4 w-4 text-indigo-400" />
                        <span className="text-sm font-semibold text-slate-100">{bench.name}</span>
                        <span className="rounded bg-indigo-500/15 px-2 py-0.5 font-mono text-[10px] text-indigo-300">
                          {benchBootloader} ({benchBootCmd})
                        </span>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                            bench.status === "busy"
                              ? "bg-amber-500/20 text-amber-300"
                              : "bg-emerald-500/15 text-emerald-300"
                          }`}
                        >
                          {bench.status}
                        </span>
                        {bench.detected_flash_chip && (
                          <span className="rounded bg-cyan-500/15 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                            Storage: {bench.detected_flash_chip}
                          </span>
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 font-mono text-[11px] text-slate-400">
                        <span>{bench.board_model}</span>
                        <span>{bench.hardware_target} / {bench.hardware_profile}</span>
                        <span>UART: {bench.serial_port} @ {bench.baud_rate}</span>
                        <span>TFTP: {bench.tftp_bind_ip} ({bench.uboot_load_addr})</span>
                      </div>
                    </div>

                    {confirmDeleteId === bench.id ? (
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => handleDeleteBench(bench.id)}
                          className="rounded bg-rose-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-500"
                        >
                          Confirm Delete
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="rounded border border-slate-700 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
                        >
                          Cancel
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(bench.id)}
                        aria-label={`Delete bench ${bench.name}`}
                        className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-rose-300 hover:bg-rose-950/60"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>

                  {/* Quick RAM-Only Verification Launcher */}
                  <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-800 pt-3 text-xs">
                    <select
                      value={selectedBuildId}
                      onChange={(e) =>
                        setSelectedBuildByBench((prev) => ({ ...prev, [bench.id]: e.target.value }))
                      }
                      aria-label={`Select build for ${bench.name}`}
                      className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
                    >
                      {builds.length === 0 ? (
                        <option value="">No firmware builds yet — build one first</option>
                      ) : (
                        builds.map((b) => (
                          <option key={b.id} value={b.id}>
                            {b.profile} ({b.openwrt_version} • {b.role} • {b.status})
                          </option>
                        ))
                      )}
                    </select>
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-300">
                      <input
                        type="checkbox"
                        checked={runWifi}
                        onChange={(e) =>
                          setWifiCheckByBench((prev) => ({ ...prev, [bench.id]: e.target.checked }))
                        }
                        className="rounded border-slate-600 bg-slate-950 text-indigo-500"
                      />
                      <Wifi className="h-3 w-3 text-indigo-400" />
                      Wi-Fi checks
                    </label>
                    <button
                      type="button"
                      disabled={builds.length === 0 || launchingBenchId === bench.id || bench.status === "busy"}
                      onClick={() => handleStartHilRun(bench)}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-40"
                    >
                      <Play className="h-3.5 w-3.5" />
                      {launchingBenchId === bench.id ? "Starting..." : "Boot & Verify in RAM"}
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Guarded Interactive UART Diagnostic Console */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/50 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-indigo-400" />
            <h3 className="text-sm font-semibold text-slate-100">
              Guarded UART Diagnostic Shell (Read-Only Safety Filter)
            </h3>
          </div>
          <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-[10px] font-medium text-amber-300">
            <ShieldAlert className="h-3 w-3" />
            mtd / ubiformat / sysupgrade / saveenv blocked
          </span>
        </div>

        <div className="mt-3 flex flex-wrap gap-1.5">
          {SAFE_DIAGNOSTIC_PRESETS.map((preset) => (
            <button
              key={preset.label}
              type="button"
              onClick={() => setUartCmd(preset.cmd)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-300 hover:border-indigo-500/50 hover:text-indigo-200"
            >
              {preset.label}
            </button>
          ))}
        </div>

        <form onSubmit={handleSendUartCommand} className="mt-3 flex flex-wrap gap-2">
          <select
            value={uartBenchId}
            onChange={(e) => setUartBenchId(e.target.value)}
            aria-label="Target HIL Bench for UART command"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
          >
            {benches.length === 0 ? (
              <option value="">Register a bench first</option>
            ) : (
              benches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name} ({b.serial_port})
                </option>
              ))
            )}
          </select>
          <input
            type="text"
            value={uartCmd}
            onChange={(e) => setUartCmd(e.target.value)}
            placeholder="Diagnostic shell command (e.g. cat /proc/mtd)"
            aria-label="Guarded UART shell command"
            className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!uartBenchId || uartRunning}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-40"
          >
            <Send className="h-3.5 w-3.5" />
            {uartRunning ? "Running..." : "Send Command"}
          </button>
        </form>

        {uartResult && (
          <div
            className={`mt-3 rounded-xl border p-3 text-xs ${
              uartResult.blocked
                ? "border-amber-500/50 bg-amber-950/35 text-amber-200"
                : uartResult.ok
                  ? "border-emerald-500/35 bg-black/70 text-emerald-200"
                  : "border-rose-500/40 bg-rose-950/30 text-rose-200"
            }`}
          >
            <div className="flex items-center justify-between gap-2 font-mono text-[11px]">
              <span>
                $ {uartResult.command} ({uartResult.serial_port})
              </span>
              <span className="font-semibold">
                {uartResult.blocked ? "BLOCKED BY GUARDRAIL" : uartResult.ok ? "OK" : "ERROR"}
              </span>
            </div>
            {uartResult.reason && <p className="mt-1.5 text-xs">{uartResult.reason}</p>}
            {uartResult.output && (
              <pre className="mt-2 max-h-48 overflow-auto font-mono text-[11px] leading-relaxed text-slate-200">
                {uartResult.output}
              </pre>
            )}
          </div>
        )}
      </section>

      {/* Recent HIL Verification Runs */}
      <section className="rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
        <h3 className="text-sm font-semibold text-slate-100">
          Recent UART / TFTP HIL Runs ({runs.length})
        </h3>
        {runs.length === 0 ? (
          <p className="mt-2 text-xs text-slate-400">
            No HIL verification runs recorded yet. Launch a RAM-only run from any registered bench above.
          </p>
        ) : (
          <div className="mt-3 space-y-2">
            {runs.map((run) => {
              const b = benchMap.get(run.bench_id);
              return (
                <div
                  key={run.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2.5">
                    <span className="font-semibold text-slate-100">
                      {b?.name ?? run.bench_id.slice(0, 8)}
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] text-slate-300">
                      {run.shadow_profile_used}
                    </span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                        run.status === "passed"
                          ? "bg-emerald-500/20 text-emerald-300"
                          : run.status === "failed" || run.status === "timed_out"
                            ? "bg-rose-500/20 text-rose-300"
                            : "bg-indigo-500/20 text-indigo-300"
                      }`}
                    >
                      {run.status}
                    </span>
                    {run.boot_duration_sec != null && (
                      <span className="font-mono text-[11px] text-slate-400">
                        {run.boot_duration_sec.toFixed(1)}s
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() => setActiveRunId(run.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
                  >
                    <Terminal className="h-3 w-3" />
                    Open UART Console
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </section>

      <HilConsoleModal
        runId={activeRunId}
        benchName={activeRunBenchName}
        onClose={() => setActiveRunId(null)}
        onRunUpdated={refresh}
      />
    </div>
  );
}
