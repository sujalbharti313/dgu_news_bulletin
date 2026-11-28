import assert from "node:assert/strict";
import { test } from "node:test";
import { safeExternalUrl } from "./safe-url.ts";

test("keeps ordinary http(s) source links", () => {
  assert.equal(safeExternalUrl("https://example.com/a?b=1#c"), "https://example.com/a?b=1#c");
  assert.equal(safeExternalUrl(" http://example.com/x "), "http://example.com/x");
});

test("drops script, data and other non-web URLs", () => {
  for (const bad of [
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    " javascript:alert(1)",
    "java\tscript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "file:///etc/passwd",
    "//evil.example/x",
    "/relative/path",
    "https://user:pass@example.com/",
    "",
    null,
    undefined,
    "https://" + "a".repeat(3000) + ".com",
  ]) {
    assert.equal(safeExternalUrl(bad as string), undefined, String(bad));
  }
});
