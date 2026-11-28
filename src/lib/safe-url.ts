/**
 * Link safety for URLs that come from outside the codebase (news sources, AI output, catalogue data). Stage 4.4.
 * The backend already accepts only http(s) source links, and React 19 refuses `javascript:` URLs; this is a third,
 * independent check at the point of rendering: anything that is not an absolute http(s) URL gets no link at all.
 */
export function safeExternalUrl(value: string | null | undefined): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 2048 || /[\u0000-\u001f\s]/.test(trimmed)) return undefined;
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    return undefined;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return undefined;
  if (!url.hostname || url.username || url.password) return undefined;
  return url.href;
}
