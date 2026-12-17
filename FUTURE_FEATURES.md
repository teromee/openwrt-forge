# OpenWrt Forge future features

These proposals are open for discussion. The [to-do list](TODO.md) tracks the next tasks.

## OpenWrt Foundry Wi-Fi Mapper

**OpenWrt Foundry** is the working name for a home Wi-Fi survey tool within Forge. It would serve enthusiasts helping friends, family and neighbors, and independent technicians who support homes on a job-by-job basis or as a small residential managed service provider.

A homeowner says video calls drop in the upstairs office. The technician creates a site, sketches the rooms or imports a floor plan, marks the AP locations and walks the route with a phone or laptop. In the office, the survey records which AP the client is using, the band and channel, and the received signal strength in dBm where the device exposes it. The technician can add a note about the dropped call or measure latency to the local gateway.

| Proposed milestone | What the technician could deliver |
| --- | --- |
| First walkthrough | A room-by-room map with labeled sample points, timestamps and the measuring device. Mark unsampled rooms and identify missing readings. A room list should also work when a floor plan is unavailable. |
| Before-and-after survey | Repeat the same points with the same client after moving an AP or changing a channel. Compare signal strength and gateway latency at the desk where calls dropped. A coverage overlay could show estimates between measured points. |
| Homeowner handoff and return visits | Export a plain-language report showing what changed, which rooms improved and where another visit may help. Keep each household’s maps and visit history in its own site. Let the technician omit floor plans and radio identifiers from a shared copy. |

## Multi-vendor access point adoption

A technician taking over support for a home may find working access points already installed. The goal is to let the homeowner keep supported equipment and let the technician manage it alongside Forge devices. Track inventory, controller-mediated management and direct adoption as distinct capabilities for each tested model.

| Proposed milestone | First question to resolve | Evidence for completing the milestone |
| --- | --- | --- |
| Ubiquiti UniFi adoption pilot | Which onboarding and management operations does the selected UniFi controller version expose for the pilot AP? | Record the controller’s role, enroll one owner-authorized AP through a supported path, assign it to the correct Forge site and verify its reported state after reboot. |
| RUCKUS adoption pilot | Which management mode and firmware does the pilot AP use, and which documented interface is available in that mode? | Record the tested combination, establish site ownership, apply one supported change and verify it on the AP. |
| EnGenius adoption pilot | Which local or cloud management path is available for the selected AP, and what permissions does the homeowner need? | Document the prerequisites, enroll the test AP, verify a supported change and demonstrate how the homeowner can disconnect Forge management. |

For each pilot, publish the tested model, firmware, management mode, supported operations and recovery steps. If the available interface permits inventory only, label that combination **inventory only** and keep adoption open. A mixed-vendor home pilot would bring the two proposals together by linking an adopted AP to its location on the survey map.
