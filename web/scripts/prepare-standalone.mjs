// Copies static assets next to the standalone server, as the Dockerfile does.
// `next build` with output: "standalone" leaves .next/static and public/ for a CDN;
// the bundled server.js serves them only if they are copied into the bundle.
import { cpSync, existsSync } from "node:fs";

if (!existsSync(".next/standalone/server.js")) {
  console.error("Run `npm run build` first (.next/standalone/server.js not found).");
  process.exit(1);
}
cpSync(".next/static", ".next/standalone/.next/static", { recursive: true });
if (existsSync("public")) cpSync("public", ".next/standalone/public", { recursive: true });
console.log("standalone bundle ready: node .next/standalone/server.js");
