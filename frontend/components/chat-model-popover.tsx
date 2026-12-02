"use client";

import { useEffect, useMemo, useState } from "react";

import { cleanModelName, configuredModelOption, filterModels } from "@/lib/models";
import { loadModelCatalog, loadProfiles, loadProviderSetting } from "@/lib/provider-cache";
import type { Connection, ProviderModel, ProviderProfile, ProviderSetting } from "@/lib/types";

import { Check, LoaderCircle, Search, Settings } from "./icons";

export function ChatModelPopover({
  connection,
  selectedModel,
  selectedProfileId,
  onSelect,
  onManageApis,
}: {
  connection: Connection;
  selectedModel: string | null;
  selectedProfileId: string | null;
  onSelect: (model: string, profileId: string | null, contextLength?: number | null) => void;
  onManageApis?: () => void;
}) {
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [defaultSetting, setDefaultSetting] = useState<ProviderSetting | null>(null);
  const [activeTab, setActiveTab] = useState<string>(selectedProfileId ?? "default");
  const [models, setModels] = useState<ProviderModel[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [metadataLoaded, setMetadataLoaded] = useState(false);

  const defaultProfile = useMemo(
    () => profiles.find((profile) => profile.is_default) ?? null,
    [profiles],
  );
  const configuredModel = defaultProfile?.model ?? defaultSetting?.model ?? null;

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      loadProfiles(connection).catch(() => [] as ProviderProfile[]),
      loadProviderSetting(connection),
    ]).then(([loadedProfiles, setting]) => {
      if (cancelled) return;
      setProfiles(loadedProfiles);
      setDefaultSetting(setting);
      setMetadataLoaded(true);
    });
    return () => {
      cancelled = true;
    };
  }, [connection]);

  useEffect(() => {
    if (!metadataLoaded) return;
    if (activeTab !== "default" && !profiles.some((profile) => profile.id === activeTab)) {
      setActiveTab("default");
      return;
    }

    let cancelled = false;
    setLoading(true);
    setError(null);

    // The "Default API" tab follows the provider the backend would actually use, not a
    // hardcoded vendor. Listing OpenRouter ids here is what sent foreign models upstream.
    const target =
      activeTab === "default"
        ? defaultProfile
          ? { kind: "profile" as const, profileId: defaultProfile.id }
          : defaultSetting && (defaultSetting.api_key_configured || defaultSetting.base_url)
            ? {
                kind: "provider" as const,
                provider: defaultSetting.provider,
                baseUrl: defaultSetting.base_url,
              }
            : null
        : (() => {
            const profile = profiles.find((item) => item.id === activeTab);
            return profile ? { kind: "profile" as const, profileId: profile.id } : null;
          })();

    const fallbackModel =
      activeTab === "default"
        ? configuredModel
        : (profiles.find((item) => item.id === activeTab)?.model ?? null);

    if (!target) {
      // No credentials to list anything, and no configured model to fall back to.
      setModels(configuredModelOption(fallbackModel));
      setError("Add an API in Settings to browse models.");
      setLoading(false);
      return () => {
        cancelled = true;
      };
    }

    void loadModelCatalog(connection, target).then((catalog) => {
      if (cancelled) return;
      setModels(catalog.models.length > 0 ? catalog.models : configuredModelOption(fallbackModel));
      if (catalog.models.length === 0 && catalog.error) setError(catalog.error);
      setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [activeTab, connection, defaultProfile, defaultSetting, profiles, configuredModel, metadataLoaded]);

  const filtered = useMemo(() => {
    const matches = filterModels(models, query);
    return matches.slice(0, 40);
  }, [models, query]);

  return (
    <div className="chat-model-popover" role="dialog" aria-label="Choose chat model">
      <div className="cmp-profiles" role="tablist" aria-label="Configured APIs">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "default"}
          className={`cmp-tab ${activeTab === "default" ? "is-active" : ""}`}
          onClick={() => setActiveTab("default")}
        >
          {defaultProfile ? `Default · ${defaultProfile.label}` : "Default API"}
        </button>
        {profiles.map((profile) => (
          <button
            type="button"
            role="tab"
            key={profile.id}
            aria-selected={activeTab === profile.id}
            className={`cmp-tab ${activeTab === profile.id ? "is-active" : ""}`}
            onClick={() => setActiveTab(profile.id)}
          >
            {profile.label}
          </button>
        ))}
      </div>

      <div className="cmp-search">
        <Search size={14} aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search model..."
          autoFocus
        />
      </div>

      {error && <p className="cmp-err">{error}</p>}

      <div className="cmp-list" role="listbox">
        {loading ? (
          <div className="cmp-loading">
            <LoaderCircle size={15} className="spin" aria-hidden="true" />
            <span>Loading models...</span>
          </div>
        ) : filtered.length === 0 ? (
          <div className="cmp-loading">No matching models.</div>
        ) : (
          filtered.map((item) => {
            const profileId = activeTab === "default" ? null : activeTab;
            const isSelected =
              selectedModel === item.id && (selectedProfileId ?? null) === profileId;
            return (
              <button
                type="button"
                role="option"
                aria-selected={isSelected}
                key={item.id}
                className={`cmp-row ${isSelected ? "is-selected" : ""}`}
                onClick={() => onSelect(item.id, profileId, item.context_length ?? null)}
              >
                <span className="cmp-row-name">
                  <strong>{cleanModelName(item)}</strong>
                  <small>{item.id}</small>
                </span>
                <span className="cmp-row-right">
                  {isSelected && <Check size={14} aria-hidden="true" />}
                </span>
              </button>
            );
          })
        )}
      </div>

      {onManageApis && (
        <button type="button" className="cmp-footer" onClick={onManageApis}>
          <Settings size={14} aria-hidden="true" />
          <span>Manage APIs in Settings</span>
        </button>
      )}
    </div>
  );
}