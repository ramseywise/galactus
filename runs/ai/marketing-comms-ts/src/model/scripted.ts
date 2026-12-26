// Offline model clients. Every test and eval drives one of these (decision U3: no real call).
import type { ModelClient, ModelRequest, ModelResult } from "./client.js";

/**
 * Returns queued responses in FIFO order and records every request it received. An empty queue
 * throws: a client that cannot answer must not invent an answer (a default would read as a pass).
 * A queued Error is thrown instead of returned, to script a failing model.
 */
export class ScriptedClient implements ModelClient {
  readonly requests: ModelRequest[] = [];
  private readonly queue: (string | Error)[];

  constructor(responses: readonly (string | Error)[]) {
    this.queue = [...responses];
  }

  complete(req: ModelRequest): Promise<ModelResult> {
    this.requests.push(req);
    const next = this.queue.shift();
    if (next === undefined) {
      return Promise.reject(new Error("scripted client: no response queued"));
    }
    if (next instanceof Error) {
      return Promise.reject(next);
    }
    return Promise.resolve({ text: next });
  }
}

/**
 * Answers every call with the same text. Used only when the server is started with the explicit
 * scripted-mode flag, to exercise the real process without a key. It is not a default: config
 * refuses to start with neither a model key nor that flag.
 */
export class FixtureClient implements ModelClient {
  readonly requests: ModelRequest[] = [];

  constructor(private readonly text: string) {}

  complete(req: ModelRequest): Promise<ModelResult> {
    this.requests.push(req);
    return Promise.resolve({ text: this.text });
  }
}
