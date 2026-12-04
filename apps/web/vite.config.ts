import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

function resolveBuildGitSha(): string {
  const envSha = (process.env.FG_GIT_SHA || process.env.GITHUB_SHA || "").trim();
  if (envSha) return envSha;
  try {
    return execSync("git rev-parse HEAD", { stdio: ["ignore", "pipe", "ignore"] }).toString().trim();
  } catch {
    return "";
  }
}

function foundryBuildMetaPlugin(): Plugin {
  return {
    name: "foundry-build-meta",
    generateBundle() {
      const pkgRaw = JSON.parse(readFileSync(resolve(__dirname, "package.json"), "utf-8")) as { version?: string };
      const fullSha = resolveBuildGitSha();
      const payload = {
        version: pkgRaw.version || "6.4.0",
        git_sha: fullSha,
        short_sha: fullSha ? fullSha.slice(0, 7) : "",
        built_at: process.env.FG_BUILD_TIME || new Date().toISOString(),
      };
      this.emitFile({
        type: "asset",
        fileName: "build-meta.json",
        source: JSON.stringify(payload, null, 2) + "\n",
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), foundryBuildMetaPlugin()],
  server: {
    port: 5173,
    proxy: {
      "/api": "http://127.0.0.1:8787",
      "/v1": "http://127.0.0.1:8787",
    },
  },
  test: {
    environment: "jsdom",
  },
});
