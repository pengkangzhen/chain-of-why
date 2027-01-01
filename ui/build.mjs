import esbuild from "esbuild";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const outPath = resolve(here, "../scripts/mcp_app.html");

const result = await esbuild.build({
  entryPoints: [resolve(here, "app.ts")],
  bundle: true,
  format: "iife",
  platform: "browser",
  target: ["es2020"],
  minify: true,
  write: false,
  logLevel: "info",
});

const js = result.outputFiles[0].text.replace(/<\/script>/gi, "<\\/script>");
const css = readFileSync(resolve(here, "styles.css"), "utf8");
const template = readFileSync(resolve(here, "template.html"), "utf8");

const html = template
  .replace("/*__STYLES__*/", () => css)
  .replace("/*__SCRIPT__*/", () => js);

writeFileSync(outPath, html, "utf8");
console.log(`Built ${outPath} (${Buffer.byteLength(html, "utf8")} bytes)`);
