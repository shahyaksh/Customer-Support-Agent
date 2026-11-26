import type { NextConfig } from "next";

const dev = process.env.NODE_ENV === "development";

const nextConfig: NextConfig = {
  // The UI is one client-rendered page, so production builds are plain static files (out/) that the API's
  // container serves next to the API: one service, one URL, no cross-origin setup.
  output: dev ? undefined : "export",
  // `next dev` and `next build` get separate output folders, so running a production build while the
  // dev server is up can't overwrite the dev server's client manifest ("Could not find the module …
  // in the React Client Manifest").
  distDir: dev ? ".next-dev" : ".next",
};

export default nextConfig;
