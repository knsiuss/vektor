import type { ProviderModel } from "./types";

/** Search across id and display name. */
export function filterModels(models: ProviderModel[], query: string): ProviderModel[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return models;
  return models.filter(
    (model) =>
      model.id.toLowerCase().includes(needle) || model.name.toLowerCase().includes(needle),
  );
}

/** 128000 -> "128k", 2000000 -> "2M", unknown -> "—". */
export function formatContextLength(value: number | null): string {
  if (!value || value <= 0) return "—";
  if (value >= 1_000_000) return `${Number((value / 1_000_000).toFixed(1))}M`;
  return `${Math.round(value / 1000)}k`;
}

/**
 * Curated fallback when a provider cannot be listed (no key, offline, unsupported endpoint).
 * Used only to keep the picker usable.
 */
export const FALLBACK_MODELS: Record<string, string[]> = {
  openai: ["openai/gpt-6.2-astra", "openai/gpt-6.2-sol", "openai/gpt-6.1-terra-pro"],
  anthropic: ["anthropic/claude-fable-5.2", "anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5"],
  google: ["google/gemini-4-neon", "google/gemini-4-hydrogen", "google/gemini-omni-1.2-flash"],
  openrouter: ["liquid/lfm-3-1.7b:free", "inclusionai/ling-3.2-flash:free", "baidu/ernie-5.5-flash-preview:free"],
  // Native Mistral ids: the api.mistral.ai endpoint rejects OpenRouter-style "mistralai/" ids.
  mistral: ["mistral-large-latest", "mistral-medium-latest", "mistral-small-latest"],
  deepseek: ["deepseek/deepseek-v4.1-flash-1017", "deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v4-pro-0813"],
  qwen: ["qwen/qwen4-max", "qwen/qwen3.8-max-prime", "qwen/qwen3.8-flash"],
  custom: [],
};

/** One option standing in for the model a provider or profile is already configured with. */
export function configuredModelOption(model: string | null | undefined): ProviderModel[] {
  if (!model) return [];
  return [{ id: model, name: model, context_length: null }];
}

export function fallbackModels(provider: string): ProviderModel[] {
  return (FALLBACK_MODELS[provider] ?? []).map((id) => ({
    id,
    name: id,
    context_length: null,
  }));
}


/** Provider names arrive as "Vendor: Model"; keep the model part for the row title. */
export function cleanModelName(model: ProviderModel): string {
  const raw = model.name?.trim() || model.id;
  const separator = raw.indexOf(": ");
  if (separator === -1) return raw;
  const vendor = raw.slice(0, separator).toLowerCase();
  const vendorSlug = model.id.split("/")[0]?.toLowerCase() ?? "";
  if (vendor === vendorSlug || vendor.startsWith(vendorSlug)) return raw.slice(separator + 2);
  return raw;
}

/** Compact label for footers: "liquid/lfm-3-1.7b:free" -> "lfm-3-1.7b". */
export function shortModelName(modelId: string | null | undefined): string {
  if (!modelId) return "";
  const withoutVendor = modelId.includes("/") ? modelId.split("/").slice(1).join("/") : modelId;
  return withoutVendor.replace(/:free$/, "");
}


