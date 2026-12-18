import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { TrackerSettingsStatus } from "../api/types";
import { renderApp } from "../test/render";
import { TrackerSettingsPanel } from "./TrackerSettingsPanel";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: {
      ...actual.api,
      trackerSettings: vi.fn(),
      saveTrackerSettings: vi.fn(),
      setTrackerSecret: vi.fn(),
    },
  };
});

const status = (url: string, passwordSet = false): TrackerSettingsStatus => ({
  aither: { configured: false },
  ncore: { configured: false },
  qbittorrent: { url, username: "admin", password_set: passwordSet, configured: Boolean(url) },
  key_management: { available: true, results: [] },
});

describe("TrackerSettingsPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.trackerSettings).mockResolvedValue(status("http://127.0.0.1:8080"));
  });

  it("keeps an unsaved address when the status is refreshed", async () => {
    const user = userEvent.setup();
    const { queryClient } = renderApp(<TrackerSettingsPanel />);

    const address = await screen.findByRole("textbox", { name: "Cím" });
    expect(address).toHaveValue("http://127.0.0.1:8080");
    await user.clear(address);
    await user.type(address, "http://192.168.1.5:8080");

    act(() => queryClient.setQueryData(["tracker-settings"], status("http://127.0.0.1:8080", true)));
    expect(screen.getByRole("textbox", { name: "Cím" })).toHaveValue("http://192.168.1.5:8080");
  });

  it("asks for the status several times after a key is saved, while the API restarts", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      vi.mocked(api.setTrackerSecret).mockResolvedValue(undefined as never);
      renderApp(<TrackerSettingsPanel />);

      await user.type(await screen.findByLabelText(/API-kulcs/), "secret");
      await user.click(screen.getAllByRole("button", { name: "Mentés" })[0]);
      expect(await screen.findByText(/A háttérszolgáltatás újraindul/)).toBeInTheDocument();
      const before = vi.mocked(api.trackerSettings).mock.calls.length;

      await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
      expect(vi.mocked(api.trackerSettings).mock.calls.length - before).toBeGreaterThanOrEqual(4);
    } finally {
      vi.useRealTimers();
    }
  });
});
