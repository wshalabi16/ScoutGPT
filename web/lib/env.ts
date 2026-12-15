import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { parseEnv } from "node:util";

// The repo keeps one .env at its root, shared with the Python ingest, but Next.js
// only reads .env files from web/. Copy in just the keys the web app needs so the
// admin DATABASE_URL never enters this process. Real environment variables win.
const WEB_KEYS = ["OPENAI_API_KEY", "READONLY_DATABASE_URL", "CHAT_MODEL"];

const rootEnv = path.resolve(process.cwd(), "..", ".env");
if (existsSync(rootEnv)) {
  const parsed = parseEnv(readFileSync(rootEnv, "utf8"));
  for (const key of WEB_KEYS) {
    if (process.env[key] === undefined && parsed[key]) process.env[key] = parsed[key];
  }
}
