// Podcast episode video — an opened Work download plays with its captions as a
// track the viewer can switch on and off. Loads the shipped page sibling with
// the real escAttr from eos.js. Personal app (gitignored) — skips when absent.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { REPO_ROOT, loadStatic } from "./shim.mjs";

const REL = "apps/personal/podcast/pages/podcast-video.js";
const opts = { skip: !fs.existsSync(path.join(REPO_ROOT, REL)) && "personal app absent" };

function load() {
  const w = loadStatic(["emptyos/web/static/eos.js", REL], {
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    setTimeout: () => 0,  // eos.js boot timers are not the page under test
    setInterval: () => 0,
  });
  assert.equal(typeof w.podcastVideoHtml, "function");
  assert.equal(typeof w.escAttr, "function");
  return w;
}

test("a video with captions carries one track, on by default, labelled with its language", opts, () => {
  const { podcastVideoHtml } = load();
  const html = podcastVideoHtml({
    video: "/podcast/api/work-video/aa/playback.mp4",
    caption_url: "/podcast/api/work-video/aa/captions.vtt",
    caption_language: "zh",
  }, 400);
  assert.equal(html,
    '<video controls src="/podcast/api/work-video/aa/playback.mp4" style="width:100%;border-radius:var(--radius-lg);max-height:400px" preload="metadata">'
    + '<track kind="captions" default src="/podcast/api/work-video/aa/captions.vtt" srclang="zh" label="Captions (zh)">'
    + "</video>");
});

test("a video without captions has no track", opts, () => {
  const { podcastVideoHtml } = load();
  assert.ok(!podcastVideoHtml({ video: "/podcast/api/audio/x.mp4" }).includes("<track"));
});

test("a language that is not a tag is left off, never written into the attribute", opts, () => {
  const { podcastVideoHtml } = load();
  for (const caption_language of ['en" onerror="x', null, "", ["en"]]) {
    const html = podcastVideoHtml({ video: "/v.mp4", caption_url: "/c.vtt", caption_language });
    assert.ok(html.includes('label="Captions">'), String(caption_language));
    assert.ok(!html.includes("srclang"), String(caption_language));
  }
});

test("urls are escaped for the attribute they land in", opts, () => {
  const { podcastVideoHtml } = load();
  const html = podcastVideoHtml({ video: '/v.mp4" autoplay x="', caption_url: "/c.vtt?a=1&b=2" });
  assert.ok(html.includes('src="/v.mp4&quot; autoplay x=&quot;"'));
  assert.ok(html.includes('src="/c.vtt?a=1&amp;b=2"'));
});
