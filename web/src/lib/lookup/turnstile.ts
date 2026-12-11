// Cloudflare Turnstile: a visitor proves they're a person before a live lookup runs.
export async function verifyTurnstile(token: string, ip: string, secret = process.env.TURNSTILE_SECRET_KEY): Promise<boolean> {
  if (!secret || !token || token.length > 2048) return false;
  const body = new URLSearchParams({ secret, response: token, remoteip: ip });
  try {
    const r = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body, cache: "no-store", signal: AbortSignal.timeout(8_000) });
    const out = (await r.json()) as { success?: boolean };
    return out.success === true;
  } catch {
    return false;
  }
}
