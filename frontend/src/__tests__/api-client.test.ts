import { describe, it, expect, vi, afterEach } from "vitest";
import { ApiError, jobs, glossaries, dashboard } from "@/lib/api/client";

describe("ApiError", () => {
  it("has correct status code", () => {
    const err = new ApiError(404, "Not found");
    expect(err.status).toBe(404);
  });

  it("has correct message", () => {
    const err = new ApiError(500, "Server error");
    expect(err.message).toBe("Server error");
  });

  it("has name ApiError", () => {
    const err = new ApiError(400, "Bad request");
    expect(err.name).toBe("ApiError");
  });

  it("is an instance of Error", () => {
    const err = new ApiError(400, "Bad request");
    expect(err).toBeInstanceOf(Error);
  });

  it("stores data when provided", () => {
    const data = { detail: "Validation failed" };
    const err = new ApiError(422, "Validation error", data);
    expect(err.data).toEqual(data);
  });
});

describe("apiFetch contract", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("omits Content-Type header when sending FormData via apiFetch and jobs.create", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        job_id: "j-1",
        status: "pending",
        progress: 0,
        current_stage: "queued",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    const file = new File(["hello world"], "test.txt", { type: "text/plain" });
    await dashboard.estimateFile(file, { source_lang: "en", target_lang: "vi" });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, init1] = fetchMock.mock.calls[0];
    const headers1 = (init1?.headers ?? {}) as Record<string, string>;
    expect(headers1["Content-Type"]).toBeUndefined();
    expect(init1?.body).toBeInstanceOf(FormData);

    await jobs.create(file, {
      source_language: "en",
      target_language: "vi",
      glossary_ids: ["g-1", "g-2"],
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [, init2] = fetchMock.mock.calls[1];
    const headers2 = (init2?.headers ?? {}) as Record<string, string>;
    expect(headers2["Content-Type"]).toBeUndefined();
    expect(init2?.body).toBeInstanceOf(FormData);
    expect((init2?.body as FormData).get("glossary_ids")).toBe("g-1,g-2");
  });

  it("extracts structured 503 detail.message instead of [object Object]", async () => {
    const payload = {
      detail: {
        error: "No AI providers available",
        message: "All keys exhausted",
        action: "Check settings",
      },
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 503,
      json: async () => payload,
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(glossaries.list()).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      message: "All keys exhausted",
    });
  });
});
