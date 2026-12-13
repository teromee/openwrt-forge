# OpenWrt Forge hardware catalog audit

Review of [the bundled catalog](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/backend/app/data/toh_seed.json) in `5d7966c`. **5 of 22** generated identifiers match a published profile key. Each release link opens the official OpenWrt metadata used for that row.

I parsed the records with Forge’s TohService and applied the [Simple Wizard naming rules](https://github.com/teromee/openwrt-forge/blob/5d7966ce898716f4186297ff90df5f52243be909/frontend/src/components/SimpleWizard.tsx#L310). I checked the release, target and exact profile key, then inspected published titles for possible matches. The release comes from each catalog record. The wizard can select a different release, which requires a fresh lookup.

**Use this as a test fixture for catalog lookup.** A matching identifier alone cannot establish hardware compatibility. Confirm the board revision, installation layout and supported image type separately. For example, Belkin RT3200 UBI shares the Linksys E8450 UBI listing. The Xiaomi AX3000T has distinct boot layouts. Leave ambiguous matches unresolved until the user identifies the variant.

| Hardware | Release and target | Wizard ID | Exact match | Published keys to review |
|---|---|---|---|---|
| Cudy WR3000S v1 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `cudy_wr3000s-v1` | Yes | `cudy_wr3000s-v1` |
| Cudy WR3000 v1 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `cudy_wr3000-v1` | Yes | `cudy_wr3000-v1` |
| Cudy RE3000 v1 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `cudy_re3000-v1` | Yes | `cudy_re3000-v1` |
| Cudy TR3000 v1 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `cudy_tr3000-v1` | Yes | `cudy_tr3000-v1` |
| GL.iNet GL-MT3000 Beryl AX | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `gl-inet_gl-mt3000-beryl-ax` | No | `glinet_gl-mt3000` |
| GL.iNet GL-MT6000 Flint 2 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `gl-inet_gl-mt6000-flint-2` | No | `glinet_gl-mt6000` |
| TP-Link Archer C7 v5 | [25.12.0 ath79/generic](https://downloads.openwrt.org/releases/25.12.0/targets/ath79/generic/profiles.json) | `tp-link_archer-c7-v5` | No | `tplink_archer-c7-v5` |
| TP-Link Archer AX23 v1 | [25.12.0 ramips/mt7621](https://downloads.openwrt.org/releases/25.12.0/targets/ramips/mt7621/profiles.json) | `tp-link_archer-ax23-v1` | No | `tplink_archer-ax23-v1` |
| TP-Link EAP225-Outdoor v1 | [25.12.0 ath79/generic](https://downloads.openwrt.org/releases/25.12.0/targets/ath79/generic/profiles.json) | `tp-link_eap225-outdoor-v1` | No | `tplink_eap225-outdoor-v1` |
| TP-Link TL-WR841N v13 | [23.05.5 ramips/mt76x8](https://downloads.openwrt.org/releases/23.05.5/targets/ramips/mt76x8/profiles.json) | `tp-link_tl-wr841n-v13` | No | `tplink_tl-wr841n-v13` |
| Linksys E8450 UBI | [25.12.0 mediatek/mt7622](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/mt7622/profiles.json) | `linksys_e8450-ubi` | Yes | `linksys_e8450-ubi` |
| Belkin RT3200 UBI | [25.12.0 mediatek/mt7622](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/mt7622/profiles.json) | `belkin_rt3200-ubi` | No | `linksys_e8450-ubi` |
| Netgear WAX202 v1 | [25.12.0 ramips/mt7621](https://downloads.openwrt.org/releases/25.12.0/targets/ramips/mt7621/profiles.json) | `netgear_wax202-v1` | No | `netgear_wax202` |
| Netgear WAX206 v1 | [25.12.0 mediatek/mt7622](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/mt7622/profiles.json) | `netgear_wax206-v1` | No | `netgear_wax206` |
| Netgear R7800 v1 | [25.12.0 ipq806x/generic](https://downloads.openwrt.org/releases/25.12.0/targets/ipq806x/generic/profiles.json) | `netgear_r7800-v1` | No | `netgear_r7800` |
| Xiaomi AX3000T v1 | [25.12.0 mediatek/filogic](https://downloads.openwrt.org/releases/25.12.0/targets/mediatek/filogic/profiles.json) | `xiaomi_ax3000t-v1` | No | `xiaomi_mi-router-ax3000t`<br>`xiaomi_mi-router-ax3000t-ubootmod` |
| Xiaomi AX3600 v1 | [25.12.0 qualcommax/ipq807x](https://downloads.openwrt.org/releases/25.12.0/targets/qualcommax/ipq807x/profiles.json) | `xiaomi_ax3600-v1` | No | `xiaomi_ax3600` |
| Ubiquiti UniFi 6 Lite U6-Lite | [25.12.0 ramips/mt7621](https://downloads.openwrt.org/releases/25.12.0/targets/ramips/mt7621/profiles.json) | `ubiquiti_unifi-6-lite-u6-lite` | No | `ubnt_unifi-6-lite` |
| Ubiquiti UniFi AC Pro UAP-AC-PRO | [25.12.0 ath79/generic](https://downloads.openwrt.org/releases/25.12.0/targets/ath79/generic/profiles.json) | `ubiquiti_unifi-ac-pro-uap-ac-pro` | No | `ubnt_unifiac-pro` |
| FriendlyElec NanoPi R4S 4GB | [25.12.0 rockchip/armv8](https://downloads.openwrt.org/releases/25.12.0/targets/rockchip/armv8/profiles.json) | `friendlyelec_nanopi-r4s-4gb` | No | `friendlyarm_nanopi-r4s`<br>`friendlyarm_nanopi-r4s-enterprise` |
| Raspberry Pi 4 Model B v1 | [25.12.0 bcm27xx/bcm2711](https://downloads.openwrt.org/releases/25.12.0/targets/bcm27xx/bcm2711/profiles.json) | `raspberry-pi_4-model-b-v1` | No | `rpi-4` |
| Generic x86-64 QEMU / PC | [25.12.0 x86/64](https://downloads.openwrt.org/releases/25.12.0/targets/x86/64/profiles.json) | `generic_x86-64-qemu-pc` | No | `generic` |
