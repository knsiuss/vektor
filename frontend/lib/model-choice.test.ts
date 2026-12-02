import { describe, expect, it } from "vitest";

import {
  MODEL_CHOICE_KEY,
  clearModelChoice,
  readModelChoice,
  validateModelChoice,
  writeModelChoice,
} from "./model-choice";
import type { ProviderProfile } from "./types";

function makeStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
    removeItem: (key: string) => {
      data.delete(key);
    },
    dump: () => Object.fromEntries(data),
  };
}

const profile = (overrides: Partial<ProviderProfile> = {}): ProviderProfile => ({
  id: "profile-1",
  label: "Mistral",
  provider: "mistral",
  model: "mistral-large-latest",
  base_url: null,
  api_key_configured: true,
  is_default: true,
  ...overrides,
});

describe("readModelChoice", () => {
  it("reads a stored choice", () => {
    const storage = makeStorage({
      [MODEL_CHOICE_KEY]: JSON.stringify({
        model: "mistral-large-latest",
        profileId: "profile-1",
        provider: "mistral",
      }),
    });

    expect(readModelChoice(storage)).toEqual({
      model: "mistral-large-latest",
      profileId: "profile-1",
      provider: "mistral",
      contextLength: null,
    });
  });

  it("migrates a legacy pick that names a profile", () => {
    const storage = makeStorage({
      vektor_selected_model: "mistral-small-latest",
      vektor_selected_profile: "profile-1",
    });

    expect(readModelChoice(storage)).toEqual({
      model: "mistral-small-latest",
      profileId: "profile-1",
      provider: null,
      contextLength: null,
    });
    expect(storage.dump()).not.toHaveProperty("vektor_selected_model");
  });

  it("drops a legacy pick with no profile instead of guessing its provider", () => {
    const storage = makeStorage({ vektor_selected_model: "liquid/lfm-3-1.7b:free" });

    expect(readModelChoice(storage)).toBeNull();
    expect(storage.dump()).not.toHaveProperty("vektor_selected_model");
  });

  it("ignores corrupt JSON", () => {
    expect(readModelChoice(makeStorage({ [MODEL_CHOICE_KEY]: "{not json" }))).toBeNull();
  });
});

describe("validateModelChoice", () => {
  it("keeps a choice whose profile still exists and stamps its provider", () => {
    const choice = {
      model: "mistral-large-latest",
      profileId: "profile-1",
      provider: null,
      contextLength: 262144,
    };

    expect(validateModelChoice(choice, [profile()], "google")).toEqual({
      model: "mistral-large-latest",
      profileId: "profile-1",
      provider: "mistral",
      contextLength: 262144,
    });
  });

  it("drops a choice whose profile was deleted", () => {
    const choice = {
      model: "mistral-large-latest",
      profileId: "gone",
      provider: null,
      contextLength: null,
    };

    expect(validateModelChoice(choice, [profile()], "mistral")).toBeNull();
  });

  it("drops a choice whose profile changed provider", () => {
    const choice = {
      model: "mistral-large-latest",
      profileId: "profile-1",
      provider: "openrouter",
      contextLength: null,
    };

    expect(validateModelChoice(choice, [profile()], "mistral")).toBeNull();
  });

  it("drops a default-tab pick when the default provider changed", () => {
    const choice = {
      model: "liquid/lfm-3-1.7b:free",
      profileId: null,
      provider: "groq",
      contextLength: null,
    };

    expect(validateModelChoice(choice, [], "mistral")).toBeNull();
  });

  it("keeps a default-tab pick for the current default provider", () => {
    const choice = {
      model: "mistral-large-latest",
      profileId: null,
      provider: "mistral",
      contextLength: 262144,
    };

    expect(validateModelChoice(choice, [], "mistral")).toEqual(choice);
  });
});

describe("validateModelChoice invariants", () => {
  it("only ever returns a choice owned by a live profile or the current default provider", () => {
    const providers = ["mistral", "google", "openrouter"] as const;
    for (const defaultProvider of providers) {
      for (const profileCount of [0, 1, 2]) {
        const profiles = Array.from({ length: profileCount }, (_, position) =>
          profile({ id: `p${position}`, provider: providers[position % providers.length] }),
        );
        for (const profileId of [null, "p0", "p1", "gone"]) {
          for (const choiceProvider of [null, ...providers, "other"]) {
            const choice = {
              model: "candidate-model",
              profileId,
              provider: choiceProvider,
              contextLength: null,
            };
            const result = validateModelChoice(choice, profiles, defaultProvider);
            if (!result) continue;

            if (result.profileId) {
              const owner = profiles.find((item) => item.id === result.profileId);
              expect(owner).toBeDefined();
              expect(result.provider).toBe(owner?.provider);
            } else {
              expect(result.provider).toBe(choiceProvider ?? defaultProvider);
            }
            expect(validateModelChoice(result, profiles, defaultProvider)).toEqual(result);
          }
        }
      }
    }
  });
});

describe("clearModelChoice", () => {
  it("removes both the current and legacy keys", () => {
    const storage = makeStorage({
      [MODEL_CHOICE_KEY]: "{}",
      vektor_selected_model: "old",
      vektor_selected_profile: "old-profile",
    });

    clearModelChoice(storage);

    expect(storage.dump()).toEqual({});
  });
});