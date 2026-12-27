import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { listUsers, setUserActive } from "@/api/user-admin";
import { installBrowserStubs } from "@/test/browserStubs";
import { Settings } from "./Settings";

vi.mock("@/api/cooperation", () => ({
  getCooperationSettings: async () => ({
    max_cooperation_depth: 2, max_cooperation_concurrency: 4, overridden: false,
  }),
  resetCooperationSettings: vi.fn(),
  saveCooperationSettings: vi.fn(),
}));
vi.mock("@/api/user-admin", () => ({ usersPageSize: 20, listUsers: vi.fn(), setUserActive: vi.fn() }));

const admin = { id: 1, uid: "admin", email: "admin@example.com", is_active: true, is_admin: true };
const other = { ...admin, id: 2, uid: "other", email: "other@example.com" };
const member = { ...admin, id: 3, uid: "member", email: "member@example.com", is_admin: false };
const navigation = { name: "User management" };

beforeEach(() => {
  installBrowserStubs();
  vi.mocked(listUsers).mockResolvedValue({ items: [member], total: 1 });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

function openPanel() {
  render(<Settings open close={() => {}} user={admin} />);
  fireEvent.click(screen.getByRole("button", navigation));
}

it("loads users only in the admin panel and protects both administrators", async () => {
  vi.mocked(listUsers).mockResolvedValue({ items: [admin, other, member], total: 3 });
  const { rerender } = render(<Settings open close={() => {}} user={member} />);
  expect(screen.queryByRole("button", navigation)).toBeNull();
  rerender(<Settings open close={() => {}} user={admin} />);
  expect(listUsers).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", navigation));
  expect(await screen.findByText(other.email)).toBeTruthy();
  expect(screen.getByText(admin.email)).toBeTruthy();
  expect(screen.getAllByRole("button", { name: /^(Disable|Enable) / })).toHaveLength(1);
  expect(screen.getByRole("button", { name: `Disable ${member.email}` })).toBeTruthy();

  rerender(<Settings open close={() => {}} user={member} />);
  expect(screen.queryByRole("button", navigation)).toBeNull();
  expect(screen.queryByText(other.email)).toBeNull();
});

it.each([true, false])("requires confirmation before changing is_active=%s and reloads", async (active) => {
  const current = { ...member, is_active: active };
  const updated = { ...member, is_active: !active };
  vi.mocked(listUsers).mockResolvedValueOnce({ items: [current], total: 1 })
    .mockResolvedValue({ items: [updated], total: 1 });
  vi.mocked(setUserActive).mockResolvedValue(updated);
  const action = active ? "Disable" : "Enable";
  const label = { name: `${action} ${member.email}` };
  openPanel();
  fireEvent.click(await screen.findByRole("button", label));
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(setUserActive).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", label));
  fireEvent.click(await screen.findByRole("button", { name: action }));
  expect(await screen.findByRole("button", {
    name: `${active ? "Enable" : "Disable"} ${member.email}`,
  })).toBeTruthy();
  expect(setUserActive).toHaveBeenCalledExactlyOnceWith(member.id, !active);
  expect(listUsers).toHaveBeenCalledTimes(2);
});

it("keeps the displayed state when disabling fails", async () => {
  vi.mocked(setUserActive).mockRejectedValue(new Error());
  openPanel();
  const label = { name: `Disable ${member.email}` };
  fireEvent.click(await screen.findByRole("button", label));
  fireEvent.click(await screen.findByRole("button", { name: "Disable" }));
  expect(await screen.findByRole("alert")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(await screen.findByRole("button", label)).toBeTruthy();
});

it("retries a failed read and returns to the last page when a filtered result disappears", async () => {
  const inactive = { ...member, is_active: false };
  vi.mocked(listUsers).mockRejectedValueOnce(new Error())
    .mockResolvedValueOnce({ items: [admin], total: 22 })
    .mockResolvedValueOnce({ items: [inactive], total: 21 })
    .mockResolvedValueOnce({ items: [inactive], total: 21 })
    .mockResolvedValueOnce({ items: [], total: 20 })
    .mockResolvedValueOnce({ items: [{ ...inactive, email: "another@example.com" }], total: 20 });
  vi.mocked(setUserActive).mockResolvedValue(member);
  openPanel();
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await screen.findByText(admin.email);
  fireEvent.click(screen.getByRole("combobox", { name: "Status" }));
  const option = await screen.findByRole("option", { name: "Inactive" });
  fireEvent.keyDown(option, { key: "Enter", code: "Enter" });
  await screen.findByText(member.email);
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  fireEvent.click(await screen.findByRole("button", { name: `Enable ${member.email}` }));
  fireEvent.click(await screen.findByRole("button", { name: "Enable" }));
  expect(await screen.findByText("another@example.com")).toBeTruthy();
  expect(vi.mocked(listUsers).mock.calls.slice(2).map(([query]) => [query.page, query.is_active]))
    .toEqual([[1, false], [2, false], [2, false], [1, false]]);
});

it("resets pagination when searching and ignores a late response from the old page", async () => {
  let finishPage!: (result: Awaited<ReturnType<typeof listUsers>>) => void;
  vi.mocked(listUsers).mockResolvedValueOnce({ items: [admin], total: 21 })
    .mockImplementationOnce(() => new Promise((resolve) => { finishPage = resolve; }));
  openPanel();
  fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
  await waitFor(() => expect(listUsers).toHaveBeenCalledTimes(2));
  expect(vi.mocked(listUsers).mock.calls[1][0].page).toBe(2);
  fireEvent.change(screen.getByRole("searchbox", { name: "Search by email or user ID" }), {
    target: { value: member.uid },
  });
  expect(await screen.findByText(member.email)).toBeTruthy();
  expect(vi.mocked(listUsers).mock.calls[2][0]).toMatchObject({ page: 1, q: member.uid });
  await act(async () => finishPage({ items: [other], total: 21 }));
  expect(screen.queryByText(other.email)).toBeNull();
  expect(screen.getByText(member.email)).toBeTruthy();
});
