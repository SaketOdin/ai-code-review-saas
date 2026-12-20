/** Lightweight unified-diff parser for display (the backend parser is authoritative). */

export interface DisplayLine {
  kind: "add" | "del" | "ctx" | "hunk";
  text: string;
  newNo: number | null;
  oldNo: number | null;
}

export interface DisplayFile {
  path: string;
  lines: DisplayLine[];
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

export function parseDiffForDisplay(text: string): DisplayFile[] {
  const files: DisplayFile[] = [];
  let cur: DisplayFile | null = null;
  let oldNo = 0;
  let newNo = 0;
  let oldLeft = 0;
  let newLeft = 0;
  for (const raw of text.replace(/\r\n/g, "\n").split("\n")) {
    if (raw.startsWith("diff --git ")) {
      const m = / b\/(.+)$/.exec(raw);
      cur = { path: m ? m[1] : raw.slice(11), lines: [] };
      files.push(cur);
      oldLeft = newLeft = 0;
      continue;
    }
    const inHunk = oldLeft > 0 || newLeft > 0;
    if (!inHunk && raw.startsWith("+++ ")) {
      const p = raw.slice(4).trim();
      if (!cur) {
        cur = { path: "", lines: [] };
        files.push(cur);
      }
      if (p !== "/dev/null") cur.path = p.replace(/^b\//, "");
      continue;
    }
    const h = HUNK.exec(raw);
    if (!inHunk && h && cur) {
      oldNo = Number(h[1]);
      oldLeft = h[2] === undefined ? 1 : Number(h[2]);
      newNo = Number(h[3]);
      newLeft = h[4] === undefined ? 1 : Number(h[4]);
      cur.lines.push({ kind: "hunk", text: raw, newNo: null, oldNo: null });
      continue;
    }
    if (!inHunk || !cur || raw.startsWith("\\")) continue;
    if (raw.startsWith("+")) {
      cur.lines.push({ kind: "add", text: raw.slice(1), newNo: newNo++, oldNo: null });
      newLeft--;
    } else if (raw.startsWith("-")) {
      cur.lines.push({ kind: "del", text: raw.slice(1), newNo: null, oldNo: oldNo++ });
      oldLeft--;
    } else if (raw.startsWith(" ") || raw === "") {
      cur.lines.push({ kind: "ctx", text: raw.slice(1), newNo: newNo++, oldNo: oldNo++ });
      oldLeft--;
      newLeft--;
    } else {
      oldLeft = newLeft = 0; // malformed hunk: stop consuming
    }
  }
  return files.filter((f) => f.path);
}

export function anchorId(file: string, line: number): string {
  return `L-${file.replace(/[^A-Za-z0-9_-]/g, "_")}-${line}`;
}
