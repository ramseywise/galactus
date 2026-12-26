// The model port. The pipeline depends on this interface only; one adapter sits behind it.
// A request always carries a timeout: no model call on a server path may hang (typescript.md).
export interface ModelRequest {
  system: string;
  prompt: string;
  maxTokens: number;
  timeoutMs: number;
}

export interface ModelResult {
  text: string;
}

export interface ModelClient {
  complete(req: ModelRequest): Promise<ModelResult>;
}
