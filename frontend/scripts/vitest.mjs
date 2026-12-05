// Runs Vitest from the folder's real path.
//
// On Windows, a terminal whose working directory has a lowercase drive letter
// (d:\ instead of D:\, as VS Code sometimes opens it) makes Vitest 4+ load two
// copies of itself, and every test file fails with "failed to find the runner".
// The real path always has the canonical casing, so start Vitest from there.
import { realpathSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";

process.chdir(realpathSync.native(process.cwd()));
const cli = resolve("node_modules", "vitest", "vitest.mjs");
const { status, signal } = spawnSync(process.execPath, [cli, ...process.argv.slice(2)], { stdio: "inherit" });
process.exit(signal ? 1 : status);
