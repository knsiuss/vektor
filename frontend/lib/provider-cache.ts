import { api, getProviderSettings, listProviderModels } from "./api";
import type { Connection, ModelCatalog, ProviderProfile, ProviderSetting } from "./types";

/** Short TTL: settings change rarely, but a new profile must show up quickly. */
const PROFILES_TTL_MS = 30_000;
/** Provider catalogues are large and change slowly. */
const CATALOG_TTL_MS = 5 * 60_000;

type CacheEntry<T> = { value: T; expiresAt: number };

export type CatalogTarget =
  | { kind: "profile"; profileId: string }
  | { kind: "provider"; provider: string; baseUrl?: string | null };

let profilesEntry: CacheEntry<ProviderProfile[]> | null = null;
let settingEntry: CacheEntry<ProviderSetting | null> | null = null;
let profilesRequest: Promise<ProviderProfile[]> | null = null;
let settingRequest: Promise<ProviderSetting | null> | null = null;
const catalogEntries = new Map<string, CacheEntry<ModelCatalog>>();
const catalogRequests = new Map<string, Promise<ModelCatalog>>();

/** Drop every cached provider answer; call after settings are saved or a profile changes. */
export function invalidateProviderCache(): void {
  profilesEntry = null;
  settingEntry = null;
  catalogEntries.clear();
}

function isFresh<T>(entry: CacheEntry<T> | null): entry is CacheEntry<T> {
  return entry !== null && entry.expiresAt > Date.now();
}

export async function loadProfiles(
  connection: Connection,
  options: { force?: boolean } = {},
): Promise<ProviderProfile[]> {
  if (!options.force && isFresh(profilesEntry)) return profilesEntry.value;
  if (profilesRequest) return profilesRequest;

  profilesRequest = api<ProviderProfile[]>("providers/profiles", connection)
    .then((profiles) => {
      profilesEntry = { value: profiles, expiresAt: Date.now() + PROFILES_TTL_MS };
      return profiles;
    })
    .finally(() => {
      profilesRequest = null;
    });
  return profilesRequest;
}

export async function loadProviderSetting(
  connection: Connection,
  options: { force?: boolean } = {},
): Promise<ProviderSetting | null> {
  if (!options.force && isFresh(settingEntry)) return settingEntry.value;
  if (settingRequest) return settingRequest;

  settingRequest = getProviderSettings(connection)
    .catch(() => null)
    .then((setting) => {
      settingEntry = { value: setting, expiresAt: Date.now() + PROFILES_TTL_MS };
      return setting;
    })
    .finally(() => {
      settingRequest = null;
    });
  return settingRequest;
}

export async function loadModelCatalog(
  connection: Connection,
  target: CatalogTarget,
  options: { force?: boolean } = {},
): Promise<ModelCatalog> {
  const key = catalogKey(target);
  const cached = catalogEntries.get(key);
  if (!options.force && cached && cached.expiresAt > Date.now()) return cached.value;

  const pending = catalogRequests.get(key);
  if (pending) return pending;

  const request = fetchCatalog(connection, target)
    .then((catalog) => {
      // Only a real answer is cached; an empty one usually means discovery failed and the
      // user may fix the key or endpoint a moment later.
      if (catalog.models.length > 0) {
        catalogEntries.set(key, { value: catalog, expiresAt: Date.now() + CATALOG_TTL_MS });
      }
      return catalog;
    })
    .finally(() => {
      catalogRequests.delete(key);
    });

  catalogRequests.set(key, request);
  return request;
}

function fetchCatalog(connection: Connection, target: CatalogTarget): Promise<ModelCatalog> {
  if (target.kind === "profile") {
    return api<ModelCatalog>(
      `providers/profiles/${encodeURIComponent(target.profileId)}/models`,
      connection,
      { method: "POST", timeoutMs: 20_000 },
    );
  }
  return listProviderModels(connection, {
    provider: target.provider,
    base_url: target.baseUrl ?? null,
    api_key: null,
  });
}

function catalogKey(target: CatalogTarget): string {
  if (target.kind === "profile") return `profile:${target.profileId}`;
  return `provider:${target.provider}:${target.baseUrl ?? ""}`;
}