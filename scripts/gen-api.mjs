// Exports the OpenAPI spec from the API, then generates TS types.
// mise.export_openapi lands in JYR-9; until then this exits with a message.
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";

if (!existsSync("apps/api/src/mise/export_openapi.py")) {
  console.error(
    "gen:api: module mise.export_openapi does not exist yet (lands in JYR-9). Nothing to generate."
  );
  process.exit(1);
}

const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { stdio: "inherit", shell: true, ...opts });
  if (r.status !== 0) process.exit(r.status ?? 1);
};

run("uv", ["run", "python", "-m", "mise.export_openapi"], { cwd: "apps/api" });
run("pnpm", [
  "dlx",
  "openapi-typescript",
  "packages/api-client/openapi.json",
  "-o",
  "packages/api-client/src/schema.d.ts",
]);
