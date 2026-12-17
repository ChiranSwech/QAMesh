import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const distDir = path.resolve(here, "dist");
const targetDir = path.resolve(here, "..", "src", "qamesh", "dashboard", "static");

if (!fs.existsSync(path.join(distDir, "index.html"))) {
  throw new Error(`Expected built dashboard index at ${distDir}`);
}

fs.rmSync(targetDir, { recursive: true, force: true });
fs.mkdirSync(targetDir, { recursive: true });
fs.cpSync(distDir, targetDir, { recursive: true });
console.log(`Synced compiled dashboard assets to ${targetDir}`);
