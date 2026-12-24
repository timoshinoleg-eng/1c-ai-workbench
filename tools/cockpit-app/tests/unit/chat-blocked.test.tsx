import { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { expect, test, vi } from "vitest";

const chatSend = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ chatSend }));

import { Chat } from "@/pages/Chat";

test("external chat has no enabled submission path while provenance is unapproved", async () => {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => root.render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><Chat /></MemoryRouter>));
  try {
    expect(container.querySelector("textarea")?.disabled).toBe(true);
    expect([...container.querySelectorAll("button")].every(button => button.disabled)).toBe(true);
    await act(async () => {
      container.querySelector("form")?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    expect(chatSend).not.toHaveBeenCalled();
    expect(container.textContent).toContain("External AI chat is blocked");
  } finally {
    await act(async () => root.unmount());
    container.remove();
  }
});
