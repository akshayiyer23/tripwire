// Makes the private room's env values. Run it yourself:  node web/scripts/room-secrets.mjs
// It asks for the passcode without showing it, and prints only derived values: a scrypt hash of
// the passcode (never the passcode), a random URL slug and a random cookie-signing secret.
// Paste them into Vercel (and web/.env.local to test locally). Nothing is written to disk.
import { randomBytes, scryptSync } from "node:crypto";
import { stdin, stdout } from "node:process";

function ask(prompt) {
  return new Promise((resolve) => {
    stdout.write(prompt);
    let value = "";
    stdin.setRawMode?.(true);
    stdin.resume();
    stdin.setEncoding("utf8");
    const onData = (ch) => {
      if (ch === "\r" || ch === "\n" || ch === "\u0004") {
        stdin.setRawMode?.(false);
        stdin.pause();
        stdin.off("data", onData);
        stdout.write("\n");
        resolve(value);
      } else if (ch === "\u0003") {
        process.exit(130);
      } else if (ch === "\u007f") {
        value = value.slice(0, -1);
      } else {
        value += ch;
      }
    };
    stdin.on("data", onData);
  });
}

const N = 16384, r = 8, p = 1; // scrypt cost; the app reads these back from the hash string
const pass = await ask("Room passcode (12+ characters, not shown): ");
if (pass.length < 12) {
  console.error("Use at least 12 characters.");
  process.exit(1);
}
const again = await ask("Again: ");
if (again !== pass) {
  console.error("They don't match.");
  process.exit(1);
}
const salt = randomBytes(16);
const hash = scryptSync(pass.normalize("NFKC"), salt, 32, { N, r, p });
console.log("\nAdd these in Vercel (Settings > Environment Variables, Production), not NEXT_PUBLIC:\n");
console.log(`ROOM_PASSCODE_HASH=scrypt:${N}:${r}:${p}:${salt.toString("base64url")}:${hash.toString("base64url")}`);
console.log(`ROOM_SLUG=${randomBytes(9).toString("base64url")}`);
console.log(`ROOM_SESSION_SECRET=${randomBytes(32).toString("base64url")}`);
console.log("ROOM_LABEL=<the room's title, your choice>");
