// Fake ORCID server for the e2e harness (web-panel design.md, Sign-in; R2.7, R3).
//
// It speaks the small part of ORCID's OAuth the panel uses, over plain Node http:
//   GET  /oauth/authorize  redirects back to redirect_uri with a one-time code and the state.
//   POST /oauth/token      exchanges the code for a token response that carries the configured iD.
// Tests steer it over a control endpoint, because the server lives in the global-setup process
// while the tests run in worker processes:
//   POST /__fake/config    JSON patch of { orcid, name, tokenError, authorizeError }.
//   POST /__fake/reset     back to the defaults and forget codes and requests.
//   GET  /__fake/requests  the requests seen since the last reset.
// The panel is pointed at it with ORCID_BASE_URL. All values are synthetic.
import { randomBytes } from "node:crypto";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";

export const DEFAULT_FAKE_ORCID_PORT = 4010;
const HOST = "127.0.0.1";

/** A documented, fictitious iD with a valid ISO 7064 11,2 check character. */
export const DEFAULT_FAKE_ORCID_ID = "0000-0002-1825-0097";
export const DEFAULT_FAKE_ORCID_NAME = "Synthetic Researcher";

export type FakeOrcidConfig = {
  /** iD returned by /oauth/token. */
  orcid: string;
  /** Display name returned by /oauth/token. */
  name: string;
  /** When true /oauth/token answers 401 invalid_client (the "token error" path). */
  tokenError: boolean;
  /** When set, /oauth/authorize redirects back with ?error=<value> instead of a code. */
  authorizeError: string | null;
};

export type FakeOrcidRequest = {
  method: string;
  path: string;
  query: Record<string, string>;
  form: Record<string, string>;
};

export type FakeOrcidServer = {
  /** Origin to use as ORCID_BASE_URL, for example http://127.0.0.1:4010. */
  baseUrl: string;
  port: number;
  /** Update the configuration directly (same process only). */
  configure(patch: Partial<FakeOrcidConfig>): void;
  reset(): void;
  requests(): FakeOrcidRequest[];
  close(): Promise<void>;
};

type IssuedCode = { orcid: string; name: string; redirectUri: string; used: boolean };

function defaults(): FakeOrcidConfig {
  return {
    orcid: DEFAULT_FAKE_ORCID_ID,
    name: DEFAULT_FAKE_ORCID_NAME,
    tokenError: false,
    authorizeError: null,
  };
}

function readBody(request: IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    request.on("data", (chunk: Buffer) => {
      size += chunk.length;
      if (size > 64 * 1024) {
        reject(new Error("request body too large"));
        request.destroy();
        return;
      }
      chunks.push(chunk);
    });
    request.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    request.on("error", reject);
  });
}

function sendJson(response: ServerResponse, status: number, body: unknown): void {
  const payload = JSON.stringify(body);
  response.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload),
  });
  response.end(payload);
}

/** A redirect target is only valid when it is an absolute http(s) URL. */
function parseRedirect(value: string | null): URL | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

export async function startFakeOrcid(
  options: { port?: number } = {},
): Promise<FakeOrcidServer> {
  let config = defaults();
  let codes = new Map<string, IssuedCode>();
  let seen: FakeOrcidRequest[] = [];

  async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
    const url = new URL(request.url ?? "/", `http://${HOST}`);
    const method = request.method ?? "GET";
    const query = Object.fromEntries(url.searchParams.entries());
    const raw = method === "POST" ? await readBody(request) : "";
    const isJson = (request.headers["content-type"] ?? "").includes("application/json");
    const form =
      method === "POST" && !isJson ? Object.fromEntries(new URLSearchParams(raw).entries()) : {};

    if (!url.pathname.startsWith("/__fake/")) {
      seen.push({ method, path: url.pathname, query, form });
    }

    if (method === "GET" && url.pathname === "/oauth/authorize") {
      const redirect = parseRedirect(url.searchParams.get("redirect_uri"));
      if (!redirect || url.searchParams.get("response_type") !== "code") {
        sendJson(response, 400, { error: "invalid_request" });
        return;
      }
      const state = url.searchParams.get("state");
      if (state !== null) redirect.searchParams.set("state", state);
      if (config.authorizeError !== null) {
        redirect.searchParams.set("error", config.authorizeError);
      } else {
        const code = `fake-code-${randomBytes(8).toString("hex")}`;
        codes.set(code, {
          orcid: config.orcid,
          name: config.name,
          redirectUri: redirect.origin + redirect.pathname,
          used: false,
        });
        redirect.searchParams.set("code", code);
      }
      response.writeHead(302, { location: redirect.toString() });
      response.end();
      return;
    }

    if (method === "POST" && url.pathname === "/oauth/token") {
      if (config.tokenError) {
        sendJson(response, 401, { error: "invalid_client", error_description: "Client not found" });
        return;
      }
      const issued = codes.get(form.code ?? "");
      if (form.grant_type !== "authorization_code" || !issued || issued.used) {
        sendJson(response, 400, { error: "invalid_grant", error_description: "Invalid code" });
        return;
      }
      issued.used = true;
      sendJson(response, 200, {
        access_token: `fake-access-${randomBytes(8).toString("hex")}`,
        token_type: "bearer",
        refresh_token: `fake-refresh-${randomBytes(8).toString("hex")}`,
        expires_in: 631138518,
        scope: "/authenticate",
        name: issued.name,
        orcid: issued.orcid,
      });
      return;
    }

    if (method === "POST" && url.pathname === "/__fake/config") {
      const patch = JSON.parse(raw || "{}") as Partial<FakeOrcidConfig>;
      config = { ...config, ...patch };
      sendJson(response, 200, config);
      return;
    }
    if (method === "POST" && url.pathname === "/__fake/reset") {
      config = defaults();
      codes = new Map();
      seen = [];
      sendJson(response, 200, config);
      return;
    }
    if (method === "GET" && url.pathname === "/__fake/requests") {
      sendJson(response, 200, seen);
      return;
    }

    sendJson(response, 404, { error: "not_found" });
  }

  const server: Server = createServer((request, response) => {
    handle(request, response).catch((error: unknown) => {
      sendJson(response, 500, { error: "fake_server_error", message: String(error) });
    });
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(options.port ?? DEFAULT_FAKE_ORCID_PORT, HOST, () => {
      server.off("error", reject);
      resolve();
    });
  });

  const port = (server.address() as AddressInfo).port;
  return {
    baseUrl: `http://${HOST}:${port}`,
    port,
    configure(patch) {
      config = { ...config, ...patch };
    },
    reset() {
      config = defaults();
      codes = new Map();
      seen = [];
    },
    requests: () => [...seen],
    close: () =>
      new Promise<void>((resolve, reject) => {
        server.close((error) => (error ? reject(error) : resolve()));
        server.closeAllConnections();
      }),
  };
}
