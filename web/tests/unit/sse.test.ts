import { describe, expect, it } from "vitest";
import { SseParser, readSse } from "@/lib/sse";

describe("SseParser", () => {
  it("parses events split across arbitrary chunk boundaries", () => {
    const p = new SseParser();
    const raw = 'event: token\ndata: {"text":"hel"}\n\nevent: finding\ndata: {"id":"f1"}\n\n';
    const out = [];
    for (const ch of raw) out.push(...p.push(ch));
    expect(out).toEqual([
      { event: "token", data: { text: "hel" } },
      { event: "finding", data: { id: "f1" } },
    ]);
  });

  it("ignores heartbeat comments and handles CRLF and multi-line data", () => {
    const p = new SseParser();
    const out = p.push(": ping\r\n\r\nevent: token\r\ndata: line1\r\ndata: line2\r\n\r\n");
    expect(out).toEqual([{ event: "token", data: "line1\nline2" }]);
  });

  it("defaults the event name to message", () => {
    expect(new SseParser().push('data: {"a":1}\n\n')).toEqual([{ event: "message", data: { a: 1 } }]);
  });

  it("readSse drains a stream, including a final unterminated event", async () => {
    const enc = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        c.enqueue(enc.encode('event: status\ndata: {"status":"running"}\n\nevent: done\n'));
        c.enqueue(enc.encode('data: {"findings":2}'));
        c.close();
      },
    });
    const seen: string[] = [];
    await readSse(body, (ev) => seen.push(ev.event));
    expect(seen).toEqual(["status", "done"]);
  });
});
