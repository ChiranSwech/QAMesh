import { describe, expect, it } from "vitest";
import { paginateItems } from "./pagination";

describe("paginateItems", () => {
  it("returns bounded, ordered slices and clamps the requested page", () => {
    const items = Array.from({ length: 205 }, (_, index) => index);

    expect(paginateItems(items, 2, 100)).toMatchObject({
      items: Array.from({ length: 100 }, (_, index) => index + 100),
      page: 2,
      page_count: 3,
      total_count: 205,
      first_item: 101,
      last_item: 200,
    });
    expect(paginateItems(items, 99, 100)).toMatchObject({
      items: [200, 201, 202, 203, 204],
      page: 3,
      first_item: 201,
      last_item: 205,
    });
    expect(paginateItems(items, -1, 100).page).toBe(1);
  });

  it("represents an empty result with one empty page", () => {
    expect(paginateItems([], 1)).toEqual({
      items: [],
      page: 1,
      page_size: 100,
      page_count: 1,
      total_count: 0,
      first_item: 0,
      last_item: 0,
    });
  });

  it("rejects invalid page sizes", () => {
    expect(() => paginateItems([1], 1, 0)).toThrow(RangeError);
    expect(() => paginateItems([1], 1, 1.5)).toThrow(RangeError);
  });
});
