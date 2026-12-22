import { createScheduledController, env, runInDurableObject, SELF } from "cloudflare:test";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import worker from "../src/index";
import { alertChannels, type AlertSecrets } from "../src/alerts";
import {
  browserSessionCookie,
  editionBody,
  encoder,
  makePng,
  publishPlaylist,
  putSigned,
  sha256Hex,
  signedHeaders,
} from "./support";

const START = Date.parse("2026-12-21T12:00:00.000Z");
const MINUTE = 60_000;
const TELEGRAM = {
  TELEGRAM_BOT_TOKEN: `123456789:${"A".repeat(35)}`,
  TELEGRAM_CHAT_ID: "42",
};
const NTFY = { NTFY_TOPIC_URL: "https://ntfy.sh/frame-test_1" };
const PATH = "/api/v1/heartbeat";

interface Sent {
  url: string;
  text: string;
}

let sent: Sent[] = [];
let warnings: string[] = [];
let errors: string[] = [];
let answer: (url: string) => Response | Promise<Response>;
let sequence = 0;

function at(minutes: number): void {
  vi.setSystemTime(new Date(START + minutes * MINUTE));
}

// One private ledger per test, driven the way the Worker drives the real one.
class Portal {
  readonly stub = env.PORTAL.getByName(`liveness-${++sequence}`);

  constructor(private readonly secrets: AlertSecrets) {}

  async put(path: string, type: "image/png" | "application/json", body: Uint8Array): Promise<Response> {
    return this.stub.fetch(`https://example.com${path}`, {
      method: "PUT",
      headers: await signedHeaders("PUT", path, type, body),
      body,
    });
  }

  async heartbeat(committedMinute: number, portalCurrent = true): Promise<void> {
    const body = heartbeatBody({
      panelCommittedAt: new Date(START + committedMinute * MINUTE).toISOString(),
      portalCurrent,
    });
    expect((await this.put(PATH, "application/json", body)).status).toBe(200);
  }

  async edition(generation: number): Promise<void> {
    const asset = makePng();
    const assetId = await sha256Hex(asset);
    expect((await this.put(`/api/v1/assets/${assetId}`, "image/png", asset)).status).toBe(201);
    const body = editionBody(assetId, generation);
    const path = `/api/v1/editions/${await sha256Hex(body)}`;
    expect((await this.put(path, "application/json", body)).status).toBe(201);
  }

  async check(secrets: AlertSecrets = this.secrets): Promise<void> {
    await runInDurableObject(this.stub, async (instance) => {
      const target = instance as unknown as { env: object };
      const original = target.env;
      target.env = { ...env, ...secrets };
      try {
        await instance.checkPanel();
      } finally {
        target.env = original;
      }
    });
  }

  async age(): Promise<string | null> {
    return (await this.stub.fetch("https://portal.internal/internal/current")).headers.get("X-Epaper-Updated-Age");
  }
}

function heartbeatBody(fields: Record<string, unknown>): Uint8Array {
  return encoder.encode(JSON.stringify({ schemaVersion: 1, ...fields }));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  at(0);
  sent = [];
  warnings = [];
  errors = [];
  answer = () => new Response("{}");
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const body = JSON.parse(String(init?.body)) as { message?: string; text?: string };
    sent.push({ url, text: body.message ?? body.text ?? "" });
    expect(init?.redirect).toBe("manual");
    return answer(url);
  });
  vi.spyOn(console, "warn").mockImplementation((text: string) => void warnings.push(text));
  vi.spyOn(console, "error").mockImplementation((text: string) => void errors.push(text));
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("panel alerts", () => {
  it("stays quiet while the panel turns pages, sends one alert and then one recovery", async () => {
    const portal = new Portal(NTFY);
    for (let minute = 0; minute <= 60; minute += 5) {
      at(minute);
      await portal.heartbeat(minute);
      await portal.check();
    }
    expect(sent).toEqual([]);

    for (let minute = 65; minute <= 300; minute += 5) {
      at(minute);
      await portal.check();
    }
    expect(sent).toEqual([
      { url: "https://ntfy.sh/", text: "墨水屏已 20 分钟没有换页，可能断电、断网或程序停止，请检查。" },
    ]);

    for (let minute = 305; minute <= 320; minute += 5) {
      at(minute);
      await portal.heartbeat(minute);
      await portal.check();
    }
    expect(sent.slice(1).map(({ text }) => text)).toEqual(["墨水屏已恢复换页，中断约 4 小时。"]);
  });

  it("alerts when the publisher is alive but the panel is not", async () => {
    const portal = new Portal(NTFY);
    for (let minute = 0; minute <= 60; minute += 5) {
      at(minute);
      await portal.edition(minute + 1);
      await portal.heartbeat(0);
      await portal.check();
    }
    expect(sent).toHaveLength(1);
  });

  it("uses editions as the signal of an older publisher without heartbeats", async () => {
    const portal = new Portal(NTFY);
    for (let minute = 0; minute <= 30; minute += 5) {
      at(minute);
      await portal.edition(minute + 1);
      await portal.check();
    }
    expect(sent).toEqual([]);
    at(50);
    await portal.check();
    expect(sent).toHaveLength(1);
  });

  it("does not alert when the publisher is rolled back to one without heartbeats", async () => {
    const portal = new Portal(NTFY);
    await portal.heartbeat(0);
    for (let minute = 5; minute <= 60; minute += 5) {
      at(minute);
      await portal.edition(minute);
      await portal.check();
    }
    expect(sent).toEqual([]);
  });

  it("retries a refused message a bounded number of times", async () => {
    answer = () => new Response("busy", { status: 429 });
    const portal = new Portal(TELEGRAM);
    await portal.heartbeat(0);
    for (let minute = 20; minute <= 200; minute += 5) {
      at(minute);
      await portal.check();
    }
    expect(sent).toHaveLength(5);
    expect(errors).toHaveLength(1);
    expect(warnings).toHaveLength(5);

    // Nobody heard about the outage, so its end is not announced either.
    answer = () => new Response("{}");
    at(205);
    await portal.heartbeat(205);
    await portal.check();
    expect(sent).toHaveLength(5);
  });

  it("retries only the channel that failed and tells it about the recovery only if it was told", async () => {
    answer = (url) => {
      if (url.startsWith("https://api.telegram.org/")) throw new Error(`failed: ${url}`);
      return new Response("{}");
    };
    const portal = new Portal({ ...NTFY, ...TELEGRAM });
    await portal.heartbeat(0);
    at(20);
    await portal.check();
    at(25);
    await portal.check();
    at(30);
    await portal.heartbeat(30);
    await portal.check();
    const hosts = sent.map(({ url }) => new URL(url).host);
    expect(hosts.filter((host) => host === "ntfy.sh")).toHaveLength(2);
    expect(hosts.filter((host) => host === "api.telegram.org")).toHaveLength(2);
    expect(warnings).toHaveLength(2);
    expect(warnings.join()).not.toContain(TELEGRAM.TELEGRAM_BOT_TOKEN);
  });

  it("does nothing and logs once without a channel, then reports an ongoing outage once one is set", async () => {
    const portal = new Portal({});
    await portal.heartbeat(0);
    for (const minute of [20, 25, 30]) {
      at(minute);
      await portal.check();
    }
    expect(sent).toEqual([]);
    expect(warnings).toHaveLength(1);
    await portal.check(NTFY);
    expect(sent).toHaveLength(1);
  });

  it("accepts only the two fixed hosts", () => {
    for (const NTFY_TOPIC_URL of [
      "http://ntfy.sh/a",
      "https://ntfy.sh.evil.example/a",
      "https://evil.example/a",
      "https://ntfy.sh/a?x=1",
      "https://ntfy.sh/a/b",
      "https://user@ntfy.sh/a",
    ]) {
      const result = alertChannels({ NTFY_TOPIC_URL });
      expect(result.channels).toEqual([]);
      expect(result.problem).not.toContain("evil");
    }
    expect(alertChannels({ TELEGRAM_BOT_TOKEN: "1/../x", TELEGRAM_CHAT_ID: "42" }).channels).toEqual([]);
    expect(alertChannels({ TELEGRAM_BOT_TOKEN: TELEGRAM.TELEGRAM_BOT_TOKEN }).channels).toEqual([]);
    expect(alertChannels({ ...NTFY, ...TELEGRAM }).channels.map(({ name }) => name)).toEqual(["ntfy", "telegram"]);
  });

  it("runs the check from the cron trigger", async () => {
    const controller = createScheduledController({ scheduledTime: new Date(START), cron: "*/5 * * * *" });
    await expect(worker.scheduled(controller, env)).resolves.toBeUndefined();
  });
});

describe("panel heartbeat", () => {
  it("is signed, exact and never ahead of the server clock", async () => {
    const portal = new Portal(NTFY);
    const panelCommittedAt = new Date(START).toISOString();
    const valid = heartbeatBody({ panelCommittedAt, portalCurrent: true });
    const headers = await signedHeaders("PUT", PATH, "application/json", valid);
    const unsigned = await portal.stub.fetch(`https://example.com${PATH}`, {
      method: "PUT",
      headers: { ...headers, "X-Epaper-Signature": "0".repeat(64) },
      body: valid,
    });
    expect(unsigned.status).toBe(401);
    for (const fields of [
      { panelCommittedAt },
      { panelCommittedAt, portalCurrent: "yes" },
      { panelCommittedAt: "yesterday", portalCurrent: true },
      { panelCommittedAt, portalCurrent: true, title: "private" },
    ]) {
      expect((await portal.put(PATH, "application/json", heartbeatBody(fields))).status).toBe(422);
    }

    await portal.heartbeat(600);
    at(20);
    await portal.check();
    expect(sent).toHaveLength(1);
  });

  it("dates the pictures by the older of the panel and the publication", async () => {
    const portal = new Portal(NTFY);
    await portal.edition(1);
    expect(await portal.age()).toBe("0");
    at(5);
    await portal.heartbeat(4); // unchanged playlist: no edition, still current
    expect(await portal.age()).toBe("60");
    at(30);
    await portal.heartbeat(30, false); // panel fine, publication refused
    expect(await portal.age()).toBe(String(25 * 60));
  });

  it("reaches the ledger through the Worker and refreshes the age even on a 304", async () => {
    vi.mocked(globalThis.fetch).mockRestore();
    await publishPlaylist(START, ["clock-a"]);
    const body = heartbeatBody({ panelCommittedAt: new Date(START - 25 * MINUTE).toISOString(), portalCurrent: true });
    expect((await putSigned(PATH, "application/json", body)).status).toBe(200);

    const Cookie = await browserSessionCookie();
    const catalog = await SELF.fetch("https://example.com/api/publications", { headers: { Cookie } });
    const unchanged = await SELF.fetch("https://example.com/api/publications", {
      headers: { Cookie, "If-None-Match": catalog.headers.get("ETag") ?? "" },
    });
    expect(unchanged.status).toBe(304);
    expect(unchanged.headers.get("X-Epaper-Updated-Age")).toBe("1500");
    const html = await (await SELF.fetch("https://example.com/", { headers: { Cookie } })).text();
    expect(html).toContain('data-updated-age="1500" data-stale-after-ms="1200000"');
    expect(html).toContain("最后更新 25 分钟前");
    expect(html).toContain("墨水屏已 25 分钟没有更新，这里是旧画面");
  });
});
