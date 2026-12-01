import assert from "node:assert/strict";
import { test } from "node:test";
import { categoryLabel, formatBytes, formatDuration, overallLabel, percentOf, sortFindings, stateLabel } from "./monitoring.ts";
import type { MonitoringFinding } from "./monitoring.ts";

const f = (key: string, severity: MonitoringFinding["severity"]): MonitoringFinding => ({
  key, severity, component: "c", title: key, detail: "", action: "", autoRetry: "", group: "db", since: null,
});

test("findings are sorted most severe first, then by key", () => {
  const out = sortFindings([f("b", "low"), f("z", "critical"), f("a", "high"), f("c", "high")]);
  assert.deepEqual(out.map((x) => x.key), ["z", "a", "c", "b"]);
});

test("plain-language labels, with unknown values passed through", () => {
  assert.equal(overallLabel("down"), "Not working");
  assert.equal(stateLabel("RECOVERY_REQUIRED"), "Needs action");
  assert.equal(stateLabel("RESOLVED"), "Fixed later");
  assert.equal(stateLabel("SOMETHING"), "SOMETHING");
  assert.equal(categoryLabel("auth"), "Sign-in refused");
  assert.equal(categoryLabel(null), "");
});

test("durations, sizes and percentages", () => {
  assert.equal(formatDuration(null), "—");
  assert.equal(formatDuration(42), "42 s");
  assert.equal(formatDuration(2035), "34 min");
  assert.equal(formatDuration(5400), "1 h 30 min");
  assert.equal(formatBytes(32446131), "31 MB");
  assert.equal(percentOf(154, 200), 77);
  assert.equal(percentOf(154, null), null);
});
