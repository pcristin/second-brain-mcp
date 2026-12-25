// A single disposable local SDK store. searchLex skips expansion, embeddings and reranking.
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { resolve } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

if (!existsSync(".benchmark") || homedir() !== resolve("home")) {
  throw new Error("Run through the benchmark client.");
}
const root = resolve(process.argv[2], "@tobilu/qmd");
const { createStore, extractSnippet } = await import(pathToFileURL(resolve(root, "dist/index.js")));
const { version } = JSON.parse(readFileSync(resolve(root, "package.json"), "utf8"));
const store = await createStore({
  dbPath: resolve("index.sqlite"),
  config: { collections: { notes: { path: resolve("project"), pattern: "wiki/*.md" } } },
});
const send = obj => process.stdout.write(JSON.stringify(obj) + "\n");

function inspect() {
  const rows = store.internal.db.prepare("SELECT path, hash FROM documents WHERE active=1").all();
  return rows.map(row => [row.path, row.hash]);
}

send({version, runtime: "node " + process.versions.node});
for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
  const {op, query, k, characters} = JSON.parse(line);
  if (op === "close") break;
  try {
    if (op === "index") {
      await store.update();
      send({ok: true});
    } else if (op === "inspect") {
      send({indexed: inspect()});
    } else if (op === "search") {
      const rows = await store.searchLex(query, {limit: k});
      const hits = rows.map(({filepath, body}) => {
        const {snippet} = extractSnippet(body, query, characters);
        const points = Array.from(snippet);
        return {
          path: filepath.replace(/^qmd:\/\/notes\//, ""),
          passages: [points.slice(0, characters).join("")],
          truncated: points.length > characters || body.length > snippet.length,
        };
      });
      send({hits});
    } else {
      send({failed: true});
    }
  } catch {
    send({failed: true});
  }
}
await store.close();
send({closed: true});
