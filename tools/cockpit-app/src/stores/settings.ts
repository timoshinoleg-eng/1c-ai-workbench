/** Settings are sourced from the Rust config file, never browser storage. */
import { create } from "zustand";

import { clearLlmCredential, loadConfig, saveConfig, withoutLlmSecret } from "@/lib/api";
import type { CockpitConfig } from "@/types/mcp";

interface SettingsState {
  config: CockpitConfig | null;
  loaded: boolean;
  loadError: string | null;
  load: () => Promise<void>;
  update: (patch: Partial<CockpitConfig>) => Promise<void>;
  reset: () => Promise<void>;
}

// An explicit owner action removes the obsolete local cache. Do not read or
// hydrate it, since pre-fix versions could have placed provider keys there.
export function removeLegacySettingsCache(): void {
  if (typeof window !== "undefined") {
    window.localStorage.removeItem("cockpit-settings");
  }
}

const DEFAULT_CONFIG: CockpitConfig = {
  dumpPath: "C:\\1c-ai-client\\dump",
  workbenchPath: "",
  codeIndexHome: "",
  helpDbPath: "",
  servers: {},
  llm: { baseUrl: "https://api.openai.com/v1", model: "gpt-4o-mini" },
};

function deriveWorkbenchPaths(config: CockpitConfig): CockpitConfig {
  if (!config.workbenchPath) {
    return config;
  }
  return {
    ...config,
    codeIndexHome: config.codeIndexHome || `${config.workbenchPath}\\generated\\code-index-home`,
    helpDbPath: config.helpDbPath || `${config.workbenchPath}\\generated\\help-index\\help-index.db`,
  };
}

export const useSettings = create<SettingsState>()((set, get) => ({
  config: null,
  loaded: false,
  loadError: null,
  load: async () => {
    try {
      const config = await loadConfig();
      set({ config, loaded: true, loadError: null });
    } catch {
      // Errors from older IPC versions may echo secrets; use a generic error.
      set({
        config: withoutLlmSecret(get().config ?? DEFAULT_CONFIG),
        loaded: true,
        loadError: "Could not load saved settings.",
      });
    }
  },
  update: async (patch) => {
    const current = get().config ?? DEFAULT_CONFIG;
    const next = withoutLlmSecret(deriveWorkbenchPaths({ ...current, ...patch }));
    await saveConfig(next);
    set({ config: next });
  },
  reset: async () => {
    await clearLlmCredential();
    await saveConfig(DEFAULT_CONFIG);
    set({ config: DEFAULT_CONFIG, loaded: true, loadError: null });
  },
}));
