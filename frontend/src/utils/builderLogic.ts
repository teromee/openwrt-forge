/** Pure builder decisions shared by the simple wizard and advanced builder. */

export interface ProfileSelection {
  profile: string;
  verified: boolean;
  requiresChoice: boolean;
  candidates: string[];
}

export function profileSelectionFromDevice(dev: {
  profile_id?: string | null;
  profile_candidates?: string[];
}): ProfileSelection {
  const candidates = (dev.profile_candidates ?? []).map((item) => item.trim()).filter(Boolean);
  if (candidates.length > 1) {
    return { profile: "", verified: false, requiresChoice: true, candidates };
  }
  const single = dev.profile_id?.trim() || candidates[0] || "";
  if (single) {
    return {
      profile: single,
      verified: true,
      requiresChoice: false,
      candidates: candidates.length > 0 ? candidates : [single],
    };
  }
  return { profile: "", verified: false, requiresChoice: false, candidates: [] };
}

export function sameServiceSet(left: string[], right: string[]): boolean {
  if (left.length !== right.length) return false;
  const a = [...left].sort();
  const b = [...right].sort();
  return a.every((value, index) => value === b[index]);
}

/**
 * Role changes follow the new role's disabled-service preset.
 * A list that differs from the previous role's preset is an explicit override
 * and is left in place.
 */
export function disabledServicesAfterRoleChange(
  previousRole: string | null,
  nextRole: string | null,
  currentDisabled: string[],
  presets: { id: string; disabled_services: string[] }[],
): string[] {
  const previous = presets.find((preset) => preset.id === previousRole);
  const next = presets.find((preset) => preset.id === nextRole);
  const previousDefault = previous?.disabled_services ?? [];
  if (!sameServiceSet(currentDisabled, previousDefault)) {
    return [...currentDisabled];
  }
  return [...(next?.disabled_services ?? [])];
}

function explicitRemovalNames(addPackages: string[], removePackages: string[]): Set<string> {
  const removed = new Set<string>();
  for (const raw of [...removePackages, ...addPackages]) {
    const cleaned = raw.trim();
    if (!cleaned.startsWith("-")) continue;
    const name = cleaned.slice(1).trim();
    if (name) removed.add(name);
  }
  return removed;
}

/** Mesh BATMAN-adv packages are added only when the user has not removed them. */
export function effectiveAddPackages(draft: {
  role: string | null;
  useBatmanAdv: boolean;
  addPackages: string[];
  removePackages: string[];
}): string[] {
  const removed = explicitRemovalNames(draft.addPackages, draft.removePackages);
  const effective = [...draft.addPackages];
  if ((draft.role === "mesh_node" || draft.role === "mesh_router") && draft.useBatmanAdv) {
    for (const pkg of ["kmod-batman-adv", "batctl-full"]) {
      if (!removed.has(pkg) && !effective.includes(pkg)) effective.push(pkg);
    }
  }
  return effective;
}
