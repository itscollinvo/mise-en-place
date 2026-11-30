import type { NextConfig } from "next";
import { fileURLToPath } from "node:url";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // @mise/api-client ships TypeScript source (main: src/index.ts), so Next must compile it.
  transpilePackages: ["@mise/api-client"],
  // The pnpm workspace root holds the lockfile; trace from there.
  outputFileTracingRoot: fileURLToPath(new URL("../../", import.meta.url)),
};

export default nextConfig;
