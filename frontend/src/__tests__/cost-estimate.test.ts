import { describe, expect, it } from "vitest";
import {
  DEFAULT_USD_TO_VND_ESTIMATE_RATE,
  estimateVndFromUsd,
} from "@/lib/utils";

describe("estimateVndFromUsd", () => {
  it("uses the documented display fallback when a job has no backend rate", () => {
    expect(estimateVndFromUsd(1)).toBe(DEFAULT_USD_TO_VND_ESTIMATE_RATE);
  });

  it("uses the rate supplied with a job", () => {
    expect(estimateVndFromUsd(2.5, 25_000)).toBe(62_500);
  });

  it("does not turn an invalid value into a cost", () => {
    expect(estimateVndFromUsd(Number.NaN, 25_000)).toBe(0);
  });
});
