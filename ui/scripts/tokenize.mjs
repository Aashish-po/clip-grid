import { readFileSync, writeFileSync, readdirSync, statSync } from "node:fs";
import { join, sep } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../src", import.meta.url));
const MAP = [
  ["#070a08", "bg"],
  ["#0a0d0b", "surface-1"],
  ["#0B100E", "surface-1"],
  ["#080c0a", "surface-1"],
  ["#121916", "surface-1"],
  ["#1A2320", "surface-2"],
  ["#26312D", "line"],
  ["#26312d", "line"],
  ["#657770", "line-input"],
  ["#EAF0ED", "fg"],
  ["#eaf0ed", "fg"],
  ["#B7C4BE", "fg-secondary"],
  ["#b7c4be", "fg-secondary"],
  ["#8A9A94", "fg-muted"],
  ["#8a9a94", "fg-muted"],
  ["#07110C", "ink"],
  ["#F2555A", "danger"],
  ["#f2555a", "danger"],
];

function walk(dir) {
  const out = [];
  for (const f of readdirSync(dir)) {
    const p = join(dir, f);
    const s = statSync(p);
    if (s.isDirectory()) out.push(...walk(p));
    else if (/\.(tsx?|css)$/.test(f)) out.push(p);
  }
  return out;
}

for (const file of walk(ROOT)) {
  if (file.includes(`${sep}styles${sep}`)) continue;
  let src = readFileSync(file, "utf8");
  const orig = src;
  for (const [hex, tok] of MAP) {
    const _re = new RegExp("\\[#?" + hex.replace("#", "") + "\\]", "gi");
    // text color
    src = src.replace(new RegExp("text-\\[" + hex + "\\]", "gi"), `text-${tok}`);
    src = src.replace(new RegExp("bg-\\[" + hex + "\\]", "gi"), `bg-${tok}`);
    src = src.replace(new RegExp("border-\\[" + hex + "\\]", "gi"), `border-${tok}`);
  }
  if (src !== orig) {
    writeFileSync(file, src);
    console.log("updated", file);
  }
}
console.log("done");
