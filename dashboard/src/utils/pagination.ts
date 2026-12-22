export interface PageSlice<T> {
  items: T[];
  page: number;
  page_size: number;
  page_count: number;
  total_count: number;
  first_item: number;
  last_item: number;
}

export function paginateItems<T>(
  items: readonly T[],
  requestedPage: number,
  pageSize = 100,
): PageSlice<T> {
  if (!Number.isInteger(pageSize) || pageSize < 1) {
    throw new RangeError("Page size must be a positive integer");
  }
  const pageCount = Math.max(1, Math.ceil(items.length / pageSize));
  const normalizedRequest = Number.isFinite(requestedPage) ? Math.trunc(requestedPage) : 1;
  const page = Math.min(pageCount, Math.max(1, normalizedRequest));
  const offset = (page - 1) * pageSize;
  return {
    items: items.slice(offset, offset + pageSize),
    page,
    page_size: pageSize,
    page_count: pageCount,
    total_count: items.length,
    first_item: items.length === 0 ? 0 : offset + 1,
    last_item: Math.min(offset + pageSize, items.length),
  };
}
