import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { type CallerIdNumber, DEFAULT_CAMPAIGN_ROTATION, type RotationSettings } from "./api";
import RotationOptions from "./RotationOptions";

vi.stubGlobal(
  "ResizeObserver",
  class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
);

const numbers: CallerIdNumber[] = [
  {
    id: 1,
    address: "+911111111111",
    label: "Mumbai",
    is_active: true,
    rotation: { weight: 2, daily_cap: 100, min_gap_seconds: 0 },
    used_today: 0,
  },
  {
    id: 2,
    address: "+912222222222",
    label: null,
    is_active: false,
    rotation: { weight: 1, daily_cap: null, min_gap_seconds: 0 },
    used_today: 0,
  },
];

function renderOptions(settings: Partial<RotationSettings> = {}) {
  const onChange = vi.fn();
  render(
    <RotationOptions
      idPrefix="t"
      settings={{ ...DEFAULT_CAMPAIGN_ROTATION, enabled: true, ...settings }}
      onChange={onChange}
      numbers={numbers}
      telephonyConfigurationId={3}
      repeatLabel="Use a different number on retry"
    />,
  );
  return onChange;
}

function switchNear(text: string) {
  const row = screen.getByText(text).closest("div.flex") as HTMLElement;
  return row.querySelector("button[role='switch']") as HTMLElement;
}

describe("RotationOptions", () => {
  it("turning sticky on turns avoid-previous off", () => {
    const onChange = renderOptions();
    fireEvent.click(switchNear("Keep the same number per customer"));
    expect(onChange).toHaveBeenCalledWith({
      sticky_per_customer: true,
      avoid_previous_on_retry: false,
    });
  });

  it("turning avoid-previous on turns sticky off", () => {
    const onChange = renderOptions({
      avoid_previous_on_retry: false,
      sticky_per_customer: true,
    });
    fireEvent.click(switchNear("Use a different number on retry"));
    expect(onChange).toHaveBeenCalledWith({
      avoid_previous_on_retry: true,
      sticky_per_customer: false,
    });
  });

  it("offers only active numbers and stores a sorted subset", () => {
    const onChange = renderOptions();
    expect(screen.getByText("+911111111111")).toBeTruthy();
    expect(screen.queryByText("+912222222222")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(onChange).toHaveBeenCalledWith({ number_ids: [1] });
  });

  it("health answer rate is edited as a percentage", () => {
    const onChange = renderOptions({
      health: { ...DEFAULT_CAMPAIGN_ROTATION.health, enabled: true },
    });
    const input = screen.getByLabelText("Pause below answer rate (%)") as HTMLInputElement;
    expect(input.value).toBe("5");
    fireEvent.change(input, { target: { value: "12.5" } });
    expect(onChange).toHaveBeenCalledWith({
      health: expect.objectContaining({ min_answer_rate: 0.125 }),
    });
  });
});
