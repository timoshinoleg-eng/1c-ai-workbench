import { beforeEach, describe, expect, test, vi } from "vitest";

const sentinel = "synthetic-not-a-real-credential";
const config = {
  dumpPath: "C:\\synthetic",
  workbenchPath: "",
  codeIndexHome: "",
  helpDbPath: "",
  servers: {},
  llm: {
    apiKey: sentinel,
    baseUrl: "https://api.openai.com/v1",
    model: "gpt-4o-mini",
  },
};

const invoke = vi.hoisted(() => vi.fn());
vi.mock("@tauri-apps/api/core", () => ({ invoke }));

import { removeLegacySettingsCache, useSettings } from "@/stores/settings";
import { clearLlmCredential, llmCredentialConfigured, setLlmCredential, saveConfig, validateConfig } from "@/lib/api";

describe("settings secret boundary", () => {
  beforeEach(() => {
    localStorage.clear();
    Object.defineProperty(window, "__TAURI_INTERNALS__", { value: {}, configurable: true });
    invoke.mockImplementation(async (command: string) =>
      command === "load_config" ? structuredClone(config) : undefined,
    );
    useSettings.setState({ config: null, loaded: false, loadError: null });
    invoke.mockClear();
  });

  test("drops legacy key from IPC load and never writes cached settings", async () => {
    await useSettings.getState().load();
    expect(JSON.stringify(useSettings.getState().config)).not.toContain(sentinel);
    expect(localStorage.getItem("cockpit-settings")).toBeNull();
  });

  test("old cache stays ignored until an explicit removal", async () => {
    localStorage.setItem("cockpit-settings", JSON.stringify({state:{config},version:0}));
    await useSettings.getState().load();
    expect(JSON.stringify(useSettings.getState().config)).not.toContain(sentinel);
    expect(localStorage.getItem("cockpit-settings")).toContain(sentinel);
    removeLegacySettingsCache();
    expect(localStorage.getItem("cockpit-settings")).toBeNull();
  });

  test("dedicated credential IPC is separate from config and returns status only", async () => {
    invoke.mockImplementation(async (command: string) =>
      command === "llm_credential_configured" ? true : undefined,
    );
    await setLlmCredential(sentinel, config.llm.baseUrl, config.llm.model);
    expect(invoke).toHaveBeenLastCalledWith("set_llm_credential", {
      credential: sentinel,
      expectedBaseUrl: config.llm.baseUrl,
      expectedModel: config.llm.model,
    });
    await saveConfig(config);
    expect(JSON.stringify(invoke.mock.lastCall)).not.toContain(sentinel);
    await validateConfig(config);
    expect(JSON.stringify(invoke.mock.lastCall)).not.toContain(sentinel);
    expect(await llmCredentialConfigured()).toBe(true);
    expect(invoke).toHaveBeenLastCalledWith("llm_credential_configured", undefined);
    await clearLlmCredential();
    expect(invoke).toHaveBeenLastCalledWith("clear_llm_credential", undefined);
    expect(JSON.stringify(useSettings.getState().config)).not.toContain(sentinel);
    expect(localStorage.getItem("cockpit-settings")).toBeNull();
  });

  test("drops injected legacy key before save_config IPC and store update", async () => {
    await useSettings.getState().update(config);
    expect(JSON.stringify(useSettings.getState().config)).not.toContain(sentinel);
    expect(JSON.stringify(invoke.mock.calls)).not.toContain(sentinel);
    expect(localStorage.getItem("cockpit-settings")).toBeNull();
  });
});
