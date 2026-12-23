# OpenWrt Forge to-do list

## Verify the alpha on a home network

- [ ] Run a router and an access point through the full build and adoption workflow. Record the hardware revision, OpenWrt release, profile ID and image digest for each. After reboot, confirm that a client receives an address from the router and reaches the network through the AP.
- [ ] Exercise the fixes from [pull request #2](https://github.com/teromee/openwrt-forge/pull/2) through the wizard. Select the same board from search and Quick Picks, then remove a package required by a selected mesh feature. Confirm both paths select the same profile and the conflicting plan is blocked before submission.
- [ ] Test a configuration push on a spare device with the OpenWrt agent installed. Record the applied revision and its acknowledgment. Then test a configuration that breaks controller connectivity and verify that the device recovers its previous settings.
- [ ] Exercise the controller with two household sites. Verify that each device can use its own site’s credentials and templates, and that a cross-site assignment is rejected. Check operator access to site records and whether ordinary build-history responses expose enrollment tokens or Wi-Fi keys.
- [ ] Check local build and QEMU preview behavior with an empty cache and disposable settings. A local-only request should produce a local result or an actionable error before any external build request.

## Prepare the first hardware-in-the-loop bench

- [ ] Select one Cudy board from the [project roadmap](README.md#project-roadmap), record its exact revision and verify the recovery procedure on the bench.
- [ ] Run the same radio, DHCP and VLAN checks against a known-good release and a candidate on that board. Save image hashes, test steps and sanitized serial logs so a second person can repeat the comparison.

## Scope the next features

- [ ] Walk one home with an installer and sketch the survey report a homeowner would want to keep. Record which measurements the installer’s phone or laptop can actually collect.
- [ ] Pick a candidate AP from each proposed vendor. Record the model, firmware, controller or management interface, available documentation and whether a test unit is available. Use those findings to choose the first adoption pilot.

See [Future features](FUTURE_FEATURES.md) for the survey workflow and proposed vendor milestones.
