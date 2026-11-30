// Exports the OpenAPI spec from the API, then generates TS types.
// Equivalent to:
//   uv run python -m mise.export_openapi > packages/api-client/openapi.json
//   openapi-typescript packages/api-client/openapi.json -o packages/api-client/src/schema.d.ts
import { spawnSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";

const run = (cmd, args, opts = {}) => {
  const r = spawnSync(cmd, args, { shell: true, encoding: "utf8", ...opts });
  if (r.status !== 0) {
    process.stderr.write(r.stderr ?? "");
    process.exit(r.status ?? 1);
  }
  return r.stdout;
};

const spec = run("uv", ["run", "python", "-m", "mise.export_openapi"], {
  cwd: "apps/api",
});
mkdirSync("packages/api-client/src", { recursive: true });
writeFileSync("packages/api-client/openapi.json", spec.replace(/\r\n/g, "\n"));

run("pnpm", [
  "--filter",
  "@mise/api-client",
  "exec",
  "openapi-typescript",
  "openapi.json",
  "-o",
  "src/schema.d.ts",
]);
