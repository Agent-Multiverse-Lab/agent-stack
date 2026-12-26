import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import type { ChatCapability } from "@/types/model";

import { ModelCapabilities } from "./ModelCapabilities";

afterEach(cleanup);

it("skips unknown upstream capabilities and prototype keys without throwing", () => {
  const mixed = [
    "chat",
    "function_calling",
    "completion",
    "json_mode",
    "vision",
    "toString",
    "constructor",
    "vision",
  ] as unknown as ChatCapability[];

  render(<ModelCapabilities capabilities={mixed} />);

  const list = screen.getByRole("list", { name: "Model capabilities" });
  expect(within(list).getAllByRole("listitem")).toHaveLength(2);
  expect(within(list).getByText("Chat")).toBeTruthy();
  expect(within(list).getByText("Vision")).toBeTruthy();
  expect(screen.queryByText("Capabilities not provided")).toBeNull();
});

it("falls back to not-provided copy when all capabilities are unknown", () => {
  const unknownOnly = [
    "completion",
    "json_mode",
    "function_calling",
    "__proto__",
  ] as unknown as ChatCapability[];

  render(<ModelCapabilities capabilities={unknownOnly} />);

  expect(screen.queryByRole("list", { name: "Model capabilities" })).toBeNull();
  expect(screen.getByText("Capabilities not provided")).toBeTruthy();
});
