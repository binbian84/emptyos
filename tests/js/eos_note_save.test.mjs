/* What the shared note editor makes of a /api/vault/write answer.
 *
 * EOS_UI._noteSaveOutcome decides whether the editor says "Saved", shows the
 * conflict dialog, or keeps the text with an error. The rule the plan row
 * (native-multiclient S4) sets: only an answer that really is a save may read
 * as one; a conflict or a network failure keeps the input and never says saved.
 * The DOM side is walked in a browser; this pins the decision.
 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { loadStatic } from "./shim.mjs";

const EOS_UI = loadStatic("emptyos/web/static/eos-components.js").EOS_UI;
const outcome = (status, payload) => ({ ...EOS_UI._noteSaveOutcome(status, payload) });

test("the helper is on the loaded bundle", () => {
  assert.equal(typeof EOS_UI._noteSaveOutcome, "function");
  assert.equal(typeof EOS_UI._saveNote, "function");
});

test("a 200 with ok:true is a save, and carries the next base", () => {
  assert.deepEqual(outcome(200, { ok: true, sha256: "a".repeat(64), status: "updated" }),
    { kind: "saved", sha256: "a".repeat(64) });
});

test("a 200 without ok:true is not a save", () => {
  assert.equal(outcome(200, { error: "No vault configured" }).kind, "error");
  assert.equal(outcome(200, {}).kind, "error");
  assert.equal(outcome(200, null).kind, "error");
  assert.equal(outcome(200, { ok: "yes" }).kind, "error");
});

test("a 409 conflict carries what the note says now", () => {
  const got = outcome(409, { conflict: true, exists: true, sha256: "b".repeat(64),
    content: "# theirs\n", error: "this note changed since the edit began" });
  assert.deepEqual(got, { kind: "conflict", exists: true, sha256: "b".repeat(64),
    content: "# theirs\n", message: "this note changed since the edit began" });
});

test("a 409 for a deleted note says it is gone", () => {
  const got = outcome(409, { conflict: true, exists: false, sha256: null, content: "" });
  assert.equal(got.kind, "conflict");
  assert.equal(got.exists, false);
  assert.equal(got.sha256, null);
});

test("a 409 that is not a conflict (a directory, not UTF-8) is an error, not a dialog", () => {
  const got = outcome(409, { error: "the existing file is not UTF-8 text, so it is not overwritten" });
  assert.equal(got.kind, "error");
  assert.match(got.message, /not UTF-8/);
});

test("any other status is an error naming what went wrong", () => {
  assert.deepEqual(outcome(403, { error: "Path outside vault" }), { kind: "error", message: "Path outside vault" });
  assert.deepEqual(outcome(502, null), { kind: "error", message: "HTTP 502" });
});
