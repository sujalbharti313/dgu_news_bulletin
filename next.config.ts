import type { NextConfig } from "next";

/**
 * Security headers for every page (Phase 4.1 audit). They change nothing visible:
 * - the site, and above all the /admin pages that hold an editor's sign-in, cannot be framed by another site
 *   (clickjacking);
 * - browsers must not guess content types, and links to sources send only the site's origin as referrer;
 * - no page may use the camera, microphone or location.
 * Stage 4.4 adds Content-Security-Policy rules that never affect the site's own scripts, styles or the 3D scene:
 * no plugins (<object>/<embed>), no <base> tag pointing elsewhere (which would redirect every relative link and
 * script), forms may only submit to this site, and pages load over https only. A full script policy (nonces) is
 * still left for later: it needs testing against the 3D scene and Next.js inline scripts.
 * Strict-Transport-Security makes browsers use https for the site from the first visit on.
 */
const securityHeaders = [
  { key: "X-Frame-Options", value: "DENY" },
  {
    key: "Content-Security-Policy",
    value: "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'; upgrade-insecure-requests",
  },
  { key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
];

const nextConfig: NextConfig = {
  poweredByHeader: false,
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
