import { execFileSync } from "node:child_process";
import { cpSync, mkdirSync, rmSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
const components = new Set(["app", "controller", "agent"]);
const component = process.argv[2];
if (!components.has(component)) {
  console.error("Usage: npm run check -- <app|controller|agent>");
  process.exit(2);
}

const run = (command, args, cwd = root, extraEnv = {}) => {
  execFileSync(command, args, {
    cwd,
    stdio: "inherit",
    env: { ...process.env, CI: "1", AWS_PAGER: "", ...extraEnv },
  });
};

const artifactRoot = resolve(root, ".artifacts", component);
mkdirSync(artifactRoot, { recursive: true });
run("npm", ["run", "typecheck", "--workspace", "talk/infrastructure"]);

if (component === "agent") {
  run("uv", [
    "run", "--project", "ref-arch", "--locked", "python", "ref-arch/package_runtime.py",
    "--adapter-source", "talk/agent/alarm_adapter.py",
    "--adapter-output", ".artifacts/agent/alarm-adapter.zip",
  ]);
} else {
  run("npm", ["run", "typecheck", "--workspace", `talk/${component}`]);
  run("npm", ["run", "build", "--workspace", `talk/${component}`]);
  run("npm", ["run", "build:backend", "--workspace", `talk/${component}`]);
  if (component === "controller") {
    const packagedWeb = resolve(artifactRoot, "backend", "web");
    rmSync(packagedWeb, { recursive: true, force: true });
    cpSync(resolve(artifactRoot, "web"), packagedWeb, { recursive: true });
  }
}

const cdkOutput = resolve(artifactRoot, "cdk");
rmSync(cdkOutput, { recursive: true, force: true });
mkdirSync(cdkOutput, { recursive: true });
  run("npx", ["tsx", "talk/infrastructure/bin/synth.ts", component], root, { CDK_OUTDIR: cdkOutput });
