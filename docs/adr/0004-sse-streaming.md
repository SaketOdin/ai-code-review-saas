# ADR 0004: Server-Sent Events for review streaming

- Status: accepted
- Date: 2026-12-18

## Context

A review takes seconds to minutes. Users should see narrative text, tool calls and findings as they appear. The traffic is one-way (server to browser) after the review is created; follow-up questions are separate requests.

## Options

- **Polling**: simple, but laggy and wasteful.
- **WebSockets**: bidirectional, but needs its own auth handshake, sticky routing and more proxy configuration, for no benefit in a one-way stream.
- **SSE**: plain HTTP, works through the Next.js proxy and standard ingresses, uses the same cookie auth and middleware as every other request.

## Decision

Use SSE with typed events: `status`, `token`, `tool`, `finding`, `error`, `done`.

- The review runs as a background task owned by an in-process `ReviewHub`, decoupled from any single connection. Subscribers receive the run's history first and then live events, so a reload or a second tab sees the whole stream; the client reducer dedupes findings by id.
- The first subscriber atomically claims the review from `pending` to `running`, so two tabs cannot start it twice.
- If the run is not in this process (another replica, or the process restarted), the endpoint sends persisted state and polls the review row until it is terminal.
- A `: ping` comment every 15 s keeps idle connections alive; the ingress disables buffering for streamed responses.
- The browser uses `fetch` plus a small incremental parser instead of `EventSource`, which allows POST (follow-ups), custom headers (CSRF) and abort on navigation.

## Consequences

- No extra protocol or infrastructure.
- Cross-replica live streaming degrades to polling (about one second of latency). A pub/sub fan-out (Redis) would remove that if needed.
- Event ids and `Last-Event-ID` resumption are not implemented; replay-from-history covers reconnects within the same process.
