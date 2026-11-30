import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { test } from "node:test";

const script = fs.readFileSync(
  new URL("../../apps/public/standard/video-digest/pages/listen.js", import.meta.url), "utf8",
);
const videoId = "PLAYWRGHTQQ";
const digestPath = "30_Resources/Web-Clips/Bank (example).md";
const transcript = [
  { text: "The river bank flooded.", start: 44.125, duration: 0.5 },
  { text: "The bank approved\ncredit.", start: 44.875, duration: 2.25 },
];

function mount(search = "", options = {}) {
  const sourceId = options.videoId || videoId;
  const sourcePath = options.digestPath || digestPath;
  const elements = new Map();
  const saved = [], seeks = [], lookups = [], toasts = [];
  const classList = { add() {}, remove() {} };
  const element = () => ({
    classList, dataset: {}, style: {}, listeners: {},
    addEventListener(name, handler) { this.listeners[name] = handler; },
    getBoundingClientRect() { return {left: 0, top: 10, bottom: 20, width: 20}; },
    querySelectorAll() { return []; },
    querySelector() { return element(); },
  });
  function get(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  const document = {
    body: { classList, appendChild() {} },
    getElementById: get, createElement: element,
    querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener() {}, removeEventListener() {},
  };
  const YT = { Player: function (id, playerOptions) {
    this.seekTo = (time, allowSeekAhead) => seeks.push([time, allowSeekAhead]);
    this.playVideo = this.pauseVideo = () => {};
    if (!options.holdPlayer) queueMicrotask(() => playerOptions.events.onReady({target: this}));
  } };
  const EOS = { toast: (...args) => toasts.push(args) };
  const window = { YT, EOS, location: { hash: "#" + encodeURIComponent(sourcePath), search } };
  const fetch = async (path, opts) => {
    if (path.startsWith("/video-digest/api/listen?")) {
      return { json: async () => ({ video_id: sourceId, transcript: options.rows || transcript }) };
    }
    if (path === "/dictionary/api/reading/lookup") {
      const payload = JSON.parse(opts.body);
      lookups.push(payload);
      const river = payload.context.startsWith("The river");
      const result = options.noLocal ? {error: "No local model"} : {
        ok: true,
        item: {
          word: "bank",
          definition: river ? "land beside a river" : "a financial institution",
          sense_label: river ? "river edge" : "financial institution",
        },
      };
      return { ok: true, json: async () => result };
    }
    if (path.startsWith("/dictionary/api/lookup?")) {
      lookups.push(path);
      return { json: async () => ({ definition: "a financial institution" }) };
    }
    assert.equal(path, "/dictionary/api/save");
    saved.push(JSON.parse(opts.body));
    return { ok: true, json: async () => options.refuseSave ? { error: "write refused" } : { ok: true } };
  };
  vm.runInNewContext(script, {
    window, document, EOS, YT, URLSearchParams, fetch, escAttr: String,
    setInterval() { return 1; }, clearInterval() {},
  });
  window.VL.open(sourcePath);
  return { window, get, saved, seeks, lookups, toasts };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

test("a catalogue hit keeps its source even when another video has the same row and time", async () => {
  const {window} = mount();
  const sources = [
    { videoId, digestPath },
    { videoId: "PLAYWRGHTRR", digestPath: "30_Resources/Web-Clips/Another bank.md" },
  ];
  const links = sources.map(source => {
    const fragment = window.VL.transcriptFragment(source.digestPath, source.videoId, transcript[1], 1);
    return new URL(fragment.source_url, "http://localhost");
  });
  assert.equal(links[0].searchParams.get("cue"), links[1].searchParams.get("cue"));
  for (const [index, link] of links.entries()) {
    const source = sources[index];
    assert.equal(link.searchParams.get("v"), source.videoId);
    assert.equal(decodeURIComponent(link.hash.slice(1)), source.digestPath);
    const reopened = mount(link.search, source);
    await settle();
    assert.equal(reopened.window.VL._state.currentLineIdx, 1);
    assert.deepEqual(reopened.seeks, [[44.875, true]]);
  }
  const crossed = mount(links[0].search, sources[1]);
  await settle();
  assert.deepEqual(crossed.seeks, []);
  assert.match(crossed.get("vd-listen-root").innerHTML, /belongs to a different video/);
});

async function selectBank(get, index) {
  await settle();
  const word = {
    ...get("bank"),
    getAttribute() { return "bank"; },
    closest() { return index === null ? null : { dataset: { idx: String(index) } }; },
  };
  get("vl-transcript").listeners.click({ target: { closest: () => word }, stopPropagation() {} });
  await settle();
}

async function saveBank(get) {
  get("vl-pop-save").listeners.click();
  await settle();
}

test("clicking a repeated word saves the selected subtitle and its precise range", async () => {
  const { get, saved, lookups, toasts } = mount();
  await selectBank(get, 1);
  await saveBank(get);
  assert.equal(saved.length, 1);
  assert.equal(saved[0].word, "bank");
  assert.equal(saved[0].sentence, "The bank approved credit.");
  assert.equal(saved[0].definition, "a financial institution");
  assert.equal(saved[0].sense_label, "financial institution");
  assert.deepEqual(lookups, [{word: "bank", context: "The bank approved credit.", contextual_only: true}]);
  assert.deepEqual(toasts, [["Saved: bank", "ok"]]);
  const source = new URL(saved[0].source_url, "http://localhost");
  assert.equal(source.pathname, "/video-digest/");
  assert.equal(source.searchParams.get("v"), videoId);
  assert.equal(source.searchParams.get("t"), "44.875");
  assert.equal(source.searchParams.get("end"), "47.125");
  assert.match(source.searchParams.get("cue"), /^1-/);
  assert.equal(decodeURIComponent(source.hash.slice(1)), digestPath);
});

test("a saved word reopens its own caption even when another has the same interval", async () => {
  const rows = [transcript[0], {...transcript[1], start: transcript[0].start, duration: transcript[0].duration}];
  const {get, saved} = mount("", {rows});
  await selectBank(get, 0);
  await saveBank(get);
  const source = new URL(saved[0].source_url, "http://localhost");
  const reopened = mount(source.search, {rows});
  await settle();
  assert.equal(saved[0].sentence, rows[0].text);
  assert.equal(reopened.window.VL._state.currentLineIdx, 0);
  assert.deepEqual(reopened.seeks, [[rows[0].start, true]]);

  const changed = mount(source.search, {rows: [{...rows[0], text: "The river bank froze."}, rows[1]]});
  await settle();
  assert.deepEqual(changed.seeks, []);
  assert.match(changed.get("vd-listen-root").innerHTML, /saved passage no longer matches/);
});

test("the clicked river context takes precedence over the spelling-only finance definition", async () => {
  const { get, saved, lookups } = mount();
  await selectBank(get, 0);
  await saveBank(get);
  assert.deepEqual(lookups, [{word: "bank", context: "The river bank flooded.", contextual_only: true}]);
  assert.equal(saved[0].definition, "land beside a river");
  assert.equal(saved[0].sense_label, "river edge");
  assert.equal(saved[0].sentence, "The river bank flooded.");
});

test("a contextual lookup miss preserves an explicitly unconfirmed passage", async () => {
  const { get, saved, lookups, window } = mount("", { noLocal: true });
  await selectBank(get, 0);
  assert.match(window.VL._state.popoverEl.innerHTML, /passage is unconfirmed/);
  await saveBank(get);
  assert.equal(lookups.length, 1);
  assert.equal(saved[0].definition, "");
  assert.equal(saved[0].sense_label, "unconfirmed-passage");
  assert.deepEqual(saved[0].sense_tags, ["unconfirmed"]);
  assert.equal(saved[0].sentence, "The river bank flooded.");
  assert.match(saved[0].source_url, /t=44\.125/);
});

test("without a selected fragment the generic word lookup is still available", async () => {
  const { get, saved, lookups } = mount();
  await selectBank(get, null);
  await saveBank(get);
  assert.deepEqual(lookups, ["/dictionary/api/lookup?word=bank"]);
  assert.equal(saved[0].definition, "a financial institution");
  assert.ok(!("source_url" in saved[0]));
});

test("a business-level save refusal does not show Saved", async () => {
  const { get, window, toasts } = mount("", { refuseSave: true });
  await selectBank(get, 0);
  await saveBank(get);
  assert.deepEqual(toasts, [["Kept for this session, but not saved to vocabulary: bank", "warn"]]);
  assert.equal(window.VL._state.capturedMoments.get("bank").sentence, "The river bank flooded.");
});

test("bad caption values never create false zero starts or ends", async () => {
  const rows = [
    {text: "Poisoned bank", start: false, duration: true},
    {text: "Blank bank", start: " ", duration: 2},
    {text: "The bank opens.", start: 0, duration: true},
  ];
  const { get, saved, seeks, window } = mount("?v=" + videoId + "&t=%20", {rows});
  await selectBank(get, 0);
  await saveBank(get);
  assert.deepEqual(seeks, []);
  assert.equal(window.VL._state.transcript.length, 1);
  assert.equal(saved[0].sentence, "The bank opens.");
  const source = new URL(saved[0].source_url, "http://localhost");
  assert.equal(source.searchParams.get("t"), "0");
  assert.ok(!source.searchParams.has("end"));
});

test("a fragment seeks the expected video to its fractional start and highlights that row", async () => {
  const { window, seeks } = mount("?v=" + videoId + "&t=44.875&end=47.125");
  await settle();
  assert.deepEqual(seeks, [[44.875, true]]);
  assert.equal(window.VL._state.currentLineIdx, 1);
});

test("a saved fragment does not play a different video at the old position", async () => {
  const { get, seeks } = mount("?v=WRONGVIDEO0&t=44.875&end=47.125");
  await settle();
  assert.deepEqual(seeks, []);
  assert.match(get("vd-listen-root").innerHTML, /belongs to a different video/);
});

function searchTranscript(get, query) {
  const field = get("vl-transcript-search");
  field.listeners.input({currentTarget: {value: query}});
  return get("vl-search-results");
}

function clickTranscriptMatch(results, index) {
  let intercepted = false;
  const link = {dataset: {idx: String(index)}, setAttribute() {}};
  results.listeners.click({
    button: 0,
    target: {closest: () => link},
    preventDefault() { intercepted = true; },
  });
  return intercepted;
}

function matchLinks(results) {
  return [...results.innerHTML.matchAll(/href="([^"]+)"/g)].map(([, href]) =>
    new URL(href.replaceAll("&amp;", "&"), "http://localhost"));
}

test("identical timed hits keep both links and seek to their own original subtitle", async () => {
  const rows = [
    {text: "Repeat <the> original phrase.", start: 44.125, duration: 0.5},
    {text: "Repeat <the> original phrase.", start: 44.875, duration: 2.25},
  ];
  const {window, get, seeks} = mount("", {rows});
  await settle();
  const results = searchTranscript(get, "REPEAT   <THE>");
  assert.equal(get("vl-search-status").textContent, "2 matches");
  assert.match(results.innerHTML, /t=44\.125.*end=44\.625/);
  assert.match(results.innerHTML, /t=44\.875.*end=47\.125/);
  assert.match(results.innerHTML, /0:44\.125<\/span>/);
  assert.match(results.innerHTML, /0:44\.875<\/span>/);
  assert.equal((results.innerHTML.match(/Repeat &lt;the&gt; original phrase\./g) || []).length, 2);
  assert.equal(clickTranscriptMatch(results, 1), true);
  assert.equal(window.VL._state.currentLineIdx, 1);
  assert.equal(clickTranscriptMatch(results, 0), true);
  assert.equal(window.VL._state.currentLineIdx, 0);
  assert.deepEqual(seeks, [[44.875, true], [44.125, true]]);
  assert.equal(get("vl-search-status").textContent, "2 matches");
});

test("no result is constructed across subtitle boundaries and unavailable timings stay unavailable", async () => {
  const {get, seeks} = mount("", {rows: [
    {text: "No timed proof", start: null, duration: null},
    {text: "The amber", start: 0, duration: 2},
    {text: "hinge was broken", start: 2.1, duration: 1},
  ]});
  await settle();
  const results = searchTranscript(get, "amber hinge");
  assert.equal(get("vl-search-status").textContent, "No matches");
  assert.equal(results.innerHTML, "");
  assert.equal(searchTranscript(get, "proof").innerHTML, "");
  assert.match(searchTranscript(get, "amber").innerHTML, /t=0/);
  assert.deepEqual(seeks, []);

  const untimed = mount("", {rows: [{text: "No timed proof", start: null, duration: null}]});
  await settle();
  assert.match(untimed.get("vd-listen-root").innerHTML, /No transcript available/);
  assert.doesNotMatch(untimed.get("vd-listen-root").innerHTML, /id="vl-transcript-search"/);
});

test("before the player is ready the jump remains a source-bound link", async () => {
  const {get, seeks} = mount("", {holdPlayer: true});
  await settle();
  const results = searchTranscript(get, "bank");
  assert.match(results.innerHTML, /\/video-digest\/\?v=PLAYWRGHTQQ.*t=44\.875/);
  assert.equal(clickTranscriptMatch(results, 1), false);
  assert.deepEqual(seeks, []);
});

test("reopened search links distinguish equal starts and equal ranges", async () => {
  const rows = [
    {text: "Repeat this first line", start: 44.875, duration: 0.5},
    {text: "Repeat this twice", start: 44.875, duration: 2.25},
    {text: "Repeat this again", start: 44.875, duration: 2.25},
  ];
  const source = mount("", {rows});
  await settle();
  const links = matchLinks(searchTranscript(source.get, "repeat this"));
  assert.equal(links.length, 3);
  const reopened = links.map(({search}) => mount(search, {rows}));
  await settle();
  assert.deepEqual(reopened.map(({window}) => window.VL._state.currentLineIdx), [0, 1, 2]);
  assert.deepEqual(reopened.map(({seeks}) => seeks), links.map(() => [[44.875, true]]));
  assert.equal(new Set(links.map(({search}) => search)).size, 3);
});

test("a changed search cue cannot act as proof of the former transcript row", async () => {
  const rows = [
    {text: "Repeat the old line", start: 44.875, duration: 0.5},
    {text: "Repeat the other line", start: 44.875, duration: 2.25},
  ];
  const source = mount("", {rows});
  await settle();
  const [first] = matchLinks(searchTranscript(source.get, "repeat"));
  const changed = mount(first.search, {rows: [{...rows[0], text: "Changed line"}, rows[1]]});
  const wrongRange = new URL(first);
  wrongRange.searchParams.set("end", "47.125");
  const tampered = mount(wrongRange.search, {rows});
  await settle();
  for (const reopened of [changed, tampered]) {
    assert.deepEqual(reopened.seeks, []);
    assert.equal(reopened.window.VL._state.currentLineIdx, -1);
    assert.match(reopened.get("vd-listen-root").innerHTML, /no longer matches this transcript/);
  }
});

// ── A saved passage whose row moved (composition ledger, 2026-11-29) ──
// A link names its caption by row, time, end and a fingerprint of the words.
// A caption added above it shifts the row while the words and times stay put,
// which used to read as "no longer matches" with nothing offered.

async function savedLinkFor(rows, index) {
  const source = mount("", {rows});
  await settle();
  const fragment = source.window.VL.transcriptFragment(digestPath, videoId, source.window.VL._state.transcript[index], index);
  return new URL(fragment.source_url, "http://localhost");
}

test("a passage that only moved to another row opens on its new row", async () => {
  const link = await savedLinkFor(transcript, 1);
  const added = {text: "A caption added above.", start: 10, duration: 1};
  const reopened = mount(link.search, {rows: [added, ...transcript]});
  await settle();
  assert.equal(reopened.window.VL._state.currentLineIdx, 2);
  assert.deepEqual(reopened.seeks, [[44.875, true]]);
  const html = reopened.get("vd-listen-root").innerHTML;
  assert.match(html, /same words at the same time/);
  assert.doesNotMatch(html, /no longer matches/);
});

test("the same words at a new time are offered, not jumped to", async () => {
  const link = await savedLinkFor(transcript, 1);
  const retimed = [transcript[0], {...transcript[1], start: 46.5}];
  const reopened = mount(link.search, {rows: retimed});
  await settle();
  assert.deepEqual(reopened.seeks, []);
  assert.equal(reopened.window.VL._state.currentLineIdx, -1);
  const html = reopened.get("vd-listen-root").innerHTML;
  assert.match(html, /no longer matches this transcript/);
  const offered = reopened.get("vl-recover-results");
  assert.match(html, /id="vl-recover-results"/);
  assert.match(html, /data-idx="1"><span class="vl-time">0:46\.5<\/span>/);
  // The offered link names the caption where it is now, so saving or sharing it is honest.
  const href = html.match(/id="vl-recover-results"[\s\S]*?href="([^"]+)"/)[1];
  const current = reopened.window.VL.transcriptFragment(digestPath, videoId, reopened.window.VL._state.transcript[1], 1);
  assert.equal(href, current.source_url);
  assert.match(href, /[?&]t=46\.5&/);
  assert.equal(clickTranscriptMatch(offered, 1), true);
  assert.equal(reopened.window.VL._state.currentLineIdx, 1);
  assert.deepEqual(reopened.seeks, [[46.5, true]]);
});

test("words that now appear several times are all listed for the reader to choose", async () => {
  const link = await savedLinkFor(transcript, 1);
  const rows = [{...transcript[1], start: 12}, transcript[0], {...transcript[1], start: 50}];
  const reopened = mount(link.search, {rows});
  await settle();
  assert.deepEqual(reopened.seeks, []);
  const html = reopened.get("vd-listen-root").innerHTML;
  assert.deepEqual([...html.matchAll(/vl-recover-results[\s\S]*?<\/ul>/g)].length, 1);
  const offered = html.match(/id="vl-recover-results"[\s\S]*?<\/ul>/)[0];
  assert.deepEqual([...offered.matchAll(/data-idx="(\d+)"/g)].map(m => m[1]), ["0", "2"]);
});

test("two identical rows at the saved time are listed, not guessed between", async () => {
  const link = await savedLinkFor(transcript, 1);
  const rows = [transcript[0], {text: "added", start: 1, duration: 1}, transcript[1], transcript[1]];
  const reopened = mount(link.search, {rows});
  await settle();
  assert.deepEqual(reopened.seeks, []);
  assert.equal(reopened.window.VL._state.currentLineIdx, -1);
  const offered = reopened.get("vd-listen-root").innerHTML.match(/id="vl-recover-results"[\s\S]*?<\/ul>/)[0];
  assert.deepEqual([...offered.matchAll(/data-idx="(\d+)"/g)].map(m => m[1]), ["2", "3"]);
  assert.match(reopened.get("vd-listen-root").innerHTML, /matches more than one caption here/);
});

test("a passage that lands on the first row after a caption above was removed still opens", async () => {
  const link = await savedLinkFor(transcript, 1);
  const reopened = mount(link.search, {rows: [transcript[1]]});
  await settle();
  assert.equal(reopened.window.VL._state.currentLineIdx, 0);
  assert.deepEqual(reopened.seeks, [[44.875, true]]);
  assert.match(reopened.get("vd-listen-root").innerHTML, /on a different row now/);
});

test("a cue not in the shape Listen writes is not recovered", async () => {
  const link = await savedLinkFor(transcript, 1);
  const fingerprint = link.searchParams.get("cue").split("-")[1];
  for (const cue of [`abc-${fingerprint}`, `-${fingerprint}`, `1.5-${fingerprint}`, fingerprint]) {
    const bad = new URL(link);
    bad.searchParams.set("cue", cue);
    const reopened = mount(bad.search, {rows: [{text: "added", start: 1, duration: 1}, ...transcript]});
    await settle();
    assert.deepEqual(reopened.seeks, [], cue);
    assert.equal(reopened.window.VL._state.currentLineIdx, -1, cue);
    assert.doesNotMatch(reopened.get("vd-listen-root").innerHTML, /vl-recover-results|different row/, cue);
  }
});

test("changed words offer nothing to choose from", async () => {
  const link = await savedLinkFor(transcript, 1);
  const reopened = mount(link.search, {rows: [transcript[0], {...transcript[1], text: "The bank declined."}]});
  await settle();
  const html = reopened.get("vd-listen-root").innerHTML;
  assert.match(html, /no longer matches this transcript/);
  assert.doesNotMatch(html, /vl-recover-results/);
});
