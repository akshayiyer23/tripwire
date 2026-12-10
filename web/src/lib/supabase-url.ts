/** The project URL only ("https://<ref>.supabase.co"): a pasted REST URL ("/rest/v1/") loses its
 *  path, and anything that isn't https fails here with a clear message instead of a vague 404. */
export function projectUrl(raw: string | undefined): string {
  const value = (raw ?? "").trim();
  let u: URL;
  try {
    u = new URL(value);
  } catch {
    throw new Error("NEXT_PUBLIC_SUPABASE_URL is not a URL. Use the project URL, like https://<ref>.supabase.co");
  }
  if (u.protocol !== "https:") throw new Error("NEXT_PUBLIC_SUPABASE_URL must start with https://");
  return u.origin;
}
