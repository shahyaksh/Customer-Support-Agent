import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // `next dev` and `next build` get separate output folders, so running a production build while the
  // dev server is up can't overwrite the dev server's client manifest ("Could not find the module …
  // in the React Client Manifest"). Vercel only runs `next build`, which keeps the default `.next`.
  distDir: process.env.NODE_ENV === "development" ? ".next-dev" : ".next",
};

export default nextConfig;
