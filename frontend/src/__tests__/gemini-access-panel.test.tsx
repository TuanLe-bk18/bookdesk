import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GeminiAccessPanel } from "@/components/settings/gemini-access-panel";

const mocks = vi.hoisted(() => ({ mutate: vi.fn(), refetch: vi.fn() }));
vi.mock("@/lib/i18n", () => ({ useLocale: () => ({ locale: "vi" }) }));
vi.mock("@/lib/api/hooks", () => ({
  useSettingsSection: (section: string) => ({ data: section === "gemini_access" ? {
    mode: "existing", paid_api_key: "", paid_project_id: "paid", paid_rpm: 60,
    paid_tpm: 250000, paid_rpd: 1000, free_projects: [],
    fallback_models: ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"],
    bridge_url: "", bridge_token: "", antigravity_model: "gemini-3.8-flash", antigravity_timeout: 600,
  } : { free_usage: [], cli_available: false }, refetch: mocks.refetch }),
  useUpdateSettings: () => ({ mutate: mocks.mutate, isPending: false }),
}));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe("Gemini access settings", () => {
  it("saves the selected route without silently enabling a project", () => {
    render(<GeminiAccessPanel />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "free" } });
    fireEvent.click(screen.getByRole("button", { name: "Thêm project" }));
    expect(screen.getByText(/Trần theo cấu hình: 20 lượt/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/quota riêng cho từng model/));
    expect(screen.getByText(/Trần theo cấu hình: 60 lượt/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Lưu nguồn Gemini" }));
    expect(mocks.mutate.mock.calls[0][0]).toMatchObject({ mode: "free", free_projects: [
      { free_tier_confirmed: false, independent_model_quotas: true },
    ] });
  });

  it("limits the free pool to five projects", () => {
    render(<GeminiAccessPanel />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "free" } });
    const add = screen.getByRole("button", { name: "Thêm project" });
    for (let i = 0; i < 5; i++) fireEvent.click(add);
    expect(add).toBeDisabled();
    expect(screen.getByText(/Trần theo cấu hình: 100 lượt/)).toBeInTheDocument();
  });

  it("shows weekly limits and unverified CLI status for Antigravity", () => {
    render(<GeminiAccessPanel />);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "antigravity" } });
    expect(screen.getByText(/quota 5 giờ và giới hạn tuần/)).toBeInTheDocument();
    expect(screen.getByText(/Chưa tìm thấy CLI ở backend/)).toBeInTheDocument();
  });
});
