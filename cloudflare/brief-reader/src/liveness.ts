import { alertChannels, type AlertChannel, type AlertSecrets } from "./alerts";

// The panel turns a page about every 5 minutes, so four missed pages in a row
// is an outage and not a slow render or a restart.
export const STALE_AFTER_MS = 20 * 60_000;
// One try per cron run (5 minutes apart) and per message.
const MAXIMUM_ATTEMPTS = 5;
// While heartbeats arrive they alone speak for the panel. An edition counts
// only for an older publisher that sends none.
const HEARTBEAT_AUTHORITY_MS = 10 * 60_000;

interface LivenessRow extends Record<string, SqlStorageValue> {
  panel_at: number | null;
  content_at: number | null;
  heartbeat_at: number | null;
  stale: number;
  outage_from: number | null;
  notice: string | null;
  attempts: number;
  audience: string;
  delivered: string;
  logged_problem: string | null;
}

export interface Heartbeat {
  panelCommittedAt: number;
  portalCurrent: boolean;
}

export function parseHeartbeat(bytes: Uint8Array): Heartbeat | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes));
  } catch (_error) {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
  const { schemaVersion, panelCommittedAt, portalCurrent } = parsed as Record<string, unknown>;
  if (
    Object.keys(parsed).length !== 3 ||
    schemaVersion !== 1 ||
    typeof portalCurrent !== "boolean" ||
    typeof panelCommittedAt !== "string" ||
    !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/u.test(panelCommittedAt)
  ) {
    return null;
  }
  const committedAt = Date.parse(panelCommittedAt);
  return Number.isFinite(committedAt) ? { panelCommittedAt: committedAt, portalCurrent } : null;
}

function names(value: string): string[] {
  return value.split(",").filter(Boolean);
}

function durationText(milliseconds: number): string {
  const minutes = Math.max(1, Math.floor(milliseconds / 60_000));
  if (minutes < 120) return `${minutes} 分钟`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} 小时` : `${Math.floor(hours / 24)} 天`;
}

/** When the panel last turned a page, and the alert state that survives restarts. */
export class PanelLiveness {
  private checking = false;

  constructor(private readonly sql: SqlStorage) {
    sql.exec(`
      CREATE TABLE IF NOT EXISTS panel_liveness (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        panel_at INTEGER,
        content_at INTEGER,
        heartbeat_at INTEGER,
        stale INTEGER NOT NULL DEFAULT 0,
        outage_from INTEGER,
        notice TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        audience TEXT NOT NULL DEFAULT '',
        delivered TEXT NOT NULL DEFAULT '',
        logged_problem TEXT
      );
      -- An upgraded portal starts from the edition it already holds.
      INSERT OR IGNORE INTO panel_liveness (singleton, panel_at, content_at)
        VALUES (1, (SELECT MAX(created_at) * 1000 FROM editions), (SELECT MAX(created_at) * 1000 FROM editions));
    `);
  }

  private row(): LivenessRow {
    return this.sql.exec<LivenessRow>("SELECT * FROM panel_liveness WHERE singleton = 1").one();
  }

  recordHeartbeat(heartbeat: Heartbeat, now: number): void {
    // A device clock that runs ahead must not postpone the alert.
    const panelAt = Math.min(heartbeat.panelCommittedAt, now);
    this.sql.exec(
      `UPDATE panel_liveness SET
         panel_at = ?,
         content_at = CASE WHEN ? THEN ? ELSE content_at END,
         heartbeat_at = ?`,
      panelAt,
      heartbeat.portalCurrent ? 1 : 0,
      now,
      now,
    );
  }

  recordEdition(now: number): void {
    this.sql.exec(
      `UPDATE panel_liveness SET
         content_at = ?,
         panel_at = CASE WHEN heartbeat_at IS NULL OR heartbeat_at < ? THEN ? ELSE panel_at END`,
      now,
      now - HEARTBEAT_AUTHORITY_MS,
      now,
    );
  }

  /** Age of what the reader shows: the older of the panel and the published pictures. */
  updatedAgeSeconds(now: number): number | null {
    const { panel_at, content_at } = this.row();
    if (panel_at === null || content_at === null) return null;
    return Math.max(0, Math.floor((now - Math.min(panel_at, content_at)) / 1000));
  }

  async check(secrets: AlertSecrets, now: number): Promise<void> {
    // A slow send must not overlap with the next cron run.
    if (this.checking) return;
    this.checking = true;
    try {
      await this.checkOnce(secrets, now);
    } finally {
      this.checking = false;
    }
  }

  private async checkOnce(secrets: AlertSecrets, now: number): Promise<void> {
    const { channels, problem } = alertChannels(secrets);
    const row = this.row();
    if (problem !== row.logged_problem) {
      if (problem !== null) console.warn(`panel alert: ${problem}`);
      this.sql.exec("UPDATE panel_liveness SET logged_problem = ?", problem);
    }
    if (channels.length === 0 || row.panel_at === null) return;

    const stale = now - row.panel_at >= STALE_AFTER_MS;
    if (stale && row.stale === 0) {
      this.sql.exec(
        `UPDATE panel_liveness SET stale = 1, outage_from = panel_at, notice = 'stale',
           attempts = 0, audience = '', delivered = ''`,
      );
    } else if (!stale && row.stale === 1) {
      // Only a channel that heard about the outage hears about its end.
      this.sql.exec(
        `UPDATE panel_liveness SET stale = 0, attempts = 0, audience = delivered, delivered = '',
           notice = CASE WHEN delivered = '' THEN NULL ELSE 'recovered' END`,
      );
    }
    await this.deliver(channels, now);
  }

  private async deliver(channels: AlertChannel[], now: number): Promise<void> {
    const row = this.row();
    if (row.notice === null || row.outage_from === null || row.panel_at === null) return;
    const audience = names(row.audience);
    const delivered = names(row.delivered);
    const waiting = channels.filter(
      ({ name }) => !delivered.includes(name) && (row.notice === "stale" || audience.includes(name)),
    );
    const text = row.notice === "stale"
      ? `墨水屏已 ${durationText(now - row.outage_from)}没有换页，可能断电、断网或程序停止，请检查。`
      : `墨水屏已恢复换页，中断约 ${durationText(row.panel_at - row.outage_from)}。`;

    // Counted before sending, so a crash in between cannot lead to endless messages.
    const attempts = row.attempts + 1;
    this.sql.exec("UPDATE panel_liveness SET attempts = ?", attempts);
    const results = await Promise.all(waiting.map(({ send }) => send(text)));
    waiting.forEach(({ name }, index) => {
      if (results[index] === true) delivered.push(name);
    });
    const finished = results.every(Boolean) || attempts >= MAXIMUM_ATTEMPTS;
    this.sql.exec(
      "UPDATE panel_liveness SET delivered = ?, notice = ?",
      delivered.join(","),
      finished ? null : row.notice,
    );
    if (finished && !results.every(Boolean)) {
      console.error(`panel alert: gave up on one ${row.notice} message after ${attempts} attempts`);
    }
  }
}
