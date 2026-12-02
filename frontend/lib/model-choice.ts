import type { ProviderProfile } from "./types";

/** A saved chat model pick: the model id, the API profile it belongs to, and its provider. */
export type ModelChoice = {
  model: string;
  profileId: string | null;
  provider: string | null;
  /** The model's published context window, when the provider listed it. */
  contextLength: number | null;
};

export const MODEL_CHOICE_KEY = "vektor_model_choice";
const LEGACY_MODEL_KEY = "vektor_selected_model";
const LEGACY_PROFILE_KEY = "vektor_selected_profile";

type StorageLike = Pick<Storage, "getItem" | "removeItem" | "setItem">;

export function readModelChoice(storage: StorageLike): ModelChoice | null {
  const stored = parseChoice(storage.getItem(MODEL_CHOICE_KEY));
  if (stored) return stored;

  // Migrate the old split keys once. A legacy pick with no profile cannot be tied to a
  // provider, so it is dropped rather than sent to whichever provider is current.
  const legacyModel = storage.getItem(LEGACY_MODEL_KEY);
  const legacyProfile = storage.getItem(LEGACY_PROFILE_KEY);
  clearModelChoice(storage);
  if (!legacyModel || !legacyProfile) return null;

  const migrated: ModelChoice = {
    model: legacyModel,
    profileId: legacyProfile,
    provider: null,
    contextLength: null,
  };
  writeModelChoice(storage, migrated);
  return migrated;
}

export function writeModelChoice(storage: StorageLike, choice: ModelChoice): void {
  try {
    storage.setItem(MODEL_CHOICE_KEY, JSON.stringify(choice));
  } catch {
    // Restricted storage: the choice simply will not survive a reload.
  }
}

export function clearModelChoice(storage: StorageLike): void {
  try {
    storage.removeItem(MODEL_CHOICE_KEY);
    storage.removeItem(LEGACY_MODEL_KEY);
    storage.removeItem(LEGACY_PROFILE_KEY);
  } catch {
    // Nothing to do when storage is unavailable.
  }
}

/**
 * Keep a saved choice only while it still points at a live profile or the default provider.
 *
 * `defaultProvider` is the provider the backend uses when the request carries no profile,
 * so a pick made against a previous default is discarded instead of being sent there.
 */
export function validateModelChoice(
  choice: ModelChoice | null,
  profiles: ProviderProfile[],
  defaultProvider: string | null,
): ModelChoice | null {
  if (!choice) return null;

  if (choice.profileId) {
    const profile = profiles.find((item) => item.id === choice.profileId);
    if (!profile) return null;
    if (choice.provider && choice.provider !== profile.provider) return null;
    return { ...choice, provider: profile.provider };
  }

  if (choice.provider && defaultProvider && choice.provider !== defaultProvider) {
    return null;
  }
  return { ...choice, provider: choice.provider ?? defaultProvider };
}

function parseChoice(raw: string | null): ModelChoice | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<ModelChoice>;
    if (typeof parsed.model !== "string" || !parsed.model) return null;
    return {
      model: parsed.model,
      profileId: typeof parsed.profileId === "string" && parsed.profileId ? parsed.profileId : null,
      provider: typeof parsed.provider === "string" && parsed.provider ? parsed.provider : null,
      contextLength:
        typeof parsed.contextLength === "number" && parsed.contextLength > 0
          ? parsed.contextLength
          : null,
    };
  } catch {
    return null;
  }
}