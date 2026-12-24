/** Keep the current library context when a filter or report selection changes. */
export function patchReportLibraryParams(current: URLSearchParams, key: string, value: string | null): URLSearchParams {
  const next = new URLSearchParams(current);
  if (value == null || value === "") next.delete(key);
  else next.set(key, value);
  return next;
}

export function reportLibrarySearch(current: URLSearchParams, name: string): string {
  return `?${patchReportLibraryParams(current, "report", name).toString()}`;
}

/** Resolve sibling report links in the library. Never redirect paths outside the open folder. */
export function reportLinkVisitor(current: URLSearchParams, source: string, reports: ReadonlyArray<{ name: string }> | undefined) {
  const directory = source.slice(0, source.lastIndexOf("/") + 1);
  const known = reports && new Set(reports.map(item => item.name));
  return (token: { type: string; href?: unknown }) => {
    if (token.type !== "link" || typeof token.href !== "string") return;
    let file: string;
    try {
      file = decodeURIComponent(token.href.replace(/^\.\//, ""));
    } catch {
      return;
    }
    if (!/^[\p{L}\p{N}_ .()-]+\.md$/u.test(file)) return;
    const name = directory + file;
    // A direct visit can load the article before the catalogue. Only resolve a dated
    // experiment filename in that interval. The API still validates the exact name.
    const waiting = !known && directory === "docs/experiments/" && /^[a-z][a-z0-9-]+-20\d\d-\d\d-\d\d\.md$/.test(file);
    if (waiting || known?.has(name)) token.href = reportLibrarySearch(current, name);
  };
}
