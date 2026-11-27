"""Narration mixin — reading a book aloud.

Split out of app.py (P4 Atomic). Owns: which speech provider reads, the
per-book voice map, splitting a paragraph into narrator and dialogue segments,
the on-disk audio cache, and the routes that speak a paragraph or serve the
cached audio.

Reaches the rest of the app through ``self``: ``_read_book_body`` and
``_resolve_slug`` on the spine. Does not import from ``.app`` (it imports
this module).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from emptyos.capabilities.speech_guard import call_direct, guard_of
from emptyos.sdk import web_route

from ._helpers import _split_paragraphs

log = logging.getLogger("emptyos.reader.narration")


class NarrationMixin:

    # Kokoro voices — local high-quality TTS via voice-api (:8602). Default.
    DEFAULT_NARRATOR_VOICE = "af_heart"

    DEFAULT_DIALOGUE_VOICE = "am_adam"

    # Curly + straight quote pairs we recognize as dialogue boundaries
    _QUOTE_PATTERN = re.compile(
        r"([“”‘’\"'][^“”‘’\"'\n]{2,}?[“”‘’\"'])"
    )

    def _audio_dir(self) -> Path:
        return self.data_subdir("audio")

    def _audio_cache_path(self, text: str, voice: str) -> Path:
        import hashlib
        h = hashlib.sha1(f"{voice}::{text}".encode("utf-8")).hexdigest()[:16]
        return self._audio_dir() / f"{h}.mp3"

    # Local-first preference order used when the user hasn't pinned a provider.
    # Cloud TTS is intentionally omitted — reader never silently sends paragraph
    # text to the cloud (Rule 19). To use cloud TTS, the user must explicitly
    # set reader.tts_provider to "edge-tts" or "openai-tts".
    # edge-tts is NOT here: its client runs in-process but the synthesis is
    # Microsoft's endpoint (trust = "service"), so it is a cloud voice. A name
    # list can go stale (a rented xtts box is cloud too), so the walks below
    # also skip anything the kernel classifies as cloud.
    _LOCAL_TTS_FALLBACK = ("kokoro", "xtts")

    # The options that mean "send it to a cloud voice" when chosen in Settings.
    _CLOUD_TTS_CHOICES = ("edge-tts", "openai-tts")

    def _preferred_tts_provider(self):
        """Resolve which speak provider reader wants. Returns provider obj or None.

        Default = 'kokoro' (local). Other options: 'xtts' (local), 'edge-tts'
        and 'openai-tts' (cloud — explicit opt-in only). 'auto' tries local
        providers in order; cloud TTS is NEVER included in the auto fallback
        because reader paragraphs are vault content.
        """
        wanted = (self.setting("reader.tts_provider", "kokoro") or "kokoro").strip()
        try:
            speak_cap = self.kernel.capabilities.get("speak")
        except Exception:
            return None
        if not speak_cap:
            return None
        providers = getattr(speak_cap, "providers", []) or []

        if wanted == "auto":
            # Local-first walk: pick the first AVAILABLE local provider.
            # We can't await here, so just return the first matching one and
            # let _speak_cached's availability check handle fallback.
            for name in self._LOCAL_TTS_FALLBACK:
                for p in providers:
                    if getattr(p, "name", "") == name and not getattr(p, "is_cloud", False):
                        return p
            return None
        for p in providers:
            if getattr(p, "name", "") != wanted:
                continue
            # A local engine's name on a cloud box (a rented xtts or kokoro) is
            # not what the user chose; only the cloud options are chosen as cloud.
            if getattr(p, "is_cloud", False) and wanted not in self._CLOUD_TTS_CHOICES:
                return None
            return p
        return None

    async def _speak_cached(self, text: str, voice: str = "") -> str | None:
        """Synthesize once per (text, voice, provider). Returns public URL or None."""
        text = (text or "").strip()
        if not text:
            return None
        provider = self._preferred_tts_provider()
        provider_tag = getattr(provider, "name", None) or "auto"
        cache_path = self._audio_cache_path(text, f"{provider_tag}::{voice or '_default'}")
        if not cache_path.exists():
            kwargs: dict = {}
            if voice:
                kwargs["voice"] = voice
            # Pinned-provider path: call provider.execute directly. Never fall
            # through to the system chain (which could pick a cloud provider
            # the user never asked for) — instead walk the local list.
            audio = None
            try_order = []
            speak_cap = None
            if provider is not None:
                try_order.append(provider)
            # Append local fallbacks (skip the one we already added)
            try:
                speak_cap = self.kernel.capabilities.get("speak")
                for name in self._LOCAL_TTS_FALLBACK:
                    for p in getattr(speak_cap, "providers", []) or []:
                        if (getattr(p, "name", "") == name and p is not provider
                                and not getattr(p, "is_cloud", False)):
                            try_order.append(p)
            except Exception:
                pass
            for p in try_order:
                try:
                    if not await p.available():
                        continue
                    # A cloud voice chosen in Settings is still scanned,
                    # switchable and audited (speech_guard); a local one is not.
                    audio = await call_direct(
                        guard_of(speak_cap), p,
                        lambda p=p: p.execute(text=text[:2000], **kwargs),
                        text=text[:2000], app=self.manifest.id)
                    if audio:
                        break
                except Exception as e:
                    log.warning("tts provider %s failed: %s", getattr(p, "name", "?"), e)
                    continue
            if not audio:
                log.warning("no local TTS provider succeeded for reader (cloud TTS deliberately not tried)")
                return None
            if not audio:
                return None
            src = Path(str(audio))
            if not src.exists():
                return None
            try:
                cache_path.write_bytes(src.read_bytes())
            except Exception as e:
                log.warning("audio cache write failed: %s", e)
                return f"/reader/api/audio/{src.name}"
        return f"/reader/api/audio-cache/{cache_path.name}"

    def _attribute_speaker(
        self, surrounding: str, characters: list[str], last_speaker: str | None
    ) -> str | None:
        """Heuristic speaker attribution from narration text near a quote.

        Looks for patterns like 'X said' / 'said X' / 'X replied' / 'X cried'
        in the narration immediately before/after the quote. Falls back to the
        last identified speaker (alternating-dialogue assumption), then None.
        """
        if not surrounding or not characters:
            return last_speaker
        speech_verbs = r"said|replied|asked|cried|whispered|murmured|shouted|answered|called|exclaimed|continued|went on|added|remarked"
        s_lower = surrounding.lower()
        for char in characters:
            name = char.lower()
            if re.search(rf"\b{re.escape(name)}\s+(?:{speech_verbs})\b", s_lower):
                return char
            if re.search(rf"\b(?:{speech_verbs})\s+{re.escape(name)}\b", s_lower):
                return char
        # alternation fallback
        if last_speaker and len(characters) >= 2:
            for c in characters:
                if c != last_speaker:
                    return c
        return last_speaker

    def _split_paragraph_segments(
        self, paragraph: str, slug: str
    ) -> list[dict]:
        """Split a paragraph into [{speaker, voice, text}, ...] segments.

        Quoted strings → dialogue (attributed to a character if possible).
        Everything else → narrator.
        """
        card = self.state_data.get("world_cards", {}).get(slug, {}) or {}
        char_names = [c.get("name") for c in (card.get("characters") or []) if c.get("name")]
        voice_map = self.state_data.get("voice_maps", {}).get(slug, {}) or {}
        narrator_voice = voice_map.get("__narrator__", self.DEFAULT_NARRATOR_VOICE)
        dialogue_voice = voice_map.get("__dialogue__", self.DEFAULT_DIALOGUE_VOICE)

        # Tokenize: alternating non-quote / quote pieces
        pieces = []
        last_end = 0
        for m in self._QUOTE_PATTERN.finditer(paragraph):
            if m.start() > last_end:
                pieces.append(("narrator", paragraph[last_end:m.start()]))
            pieces.append(("quote", m.group(1)))
            last_end = m.end()
        if last_end < len(paragraph):
            pieces.append(("narrator", paragraph[last_end:]))

        if not pieces:
            return [{"speaker": "narrator", "voice": narrator_voice, "text": paragraph}]

        segments: list[dict] = []
        last_speaker: str | None = None
        for i, (kind, text) in enumerate(pieces):
            text = text.strip()
            if not text:
                continue
            if kind == "narrator":
                segments.append({"speaker": "narrator", "voice": narrator_voice, "text": text})
            else:
                # Strip the surrounding quote marks for cleaner TTS, keep the words
                inner = re.sub(r"^[“”‘’\"']", "", text)
                inner = re.sub(r"[“”‘’\"']$", "", inner).strip()
                if not inner:
                    continue
                # Attribution: look at narrator text immediately before AND after
                before_ctx = pieces[i - 1][1] if i > 0 and pieces[i - 1][0] == "narrator" else ""
                after_ctx = pieces[i + 1][1] if i + 1 < len(pieces) and pieces[i + 1][0] == "narrator" else ""
                speaker = self._attribute_speaker(before_ctx + " " + after_ctx, char_names, last_speaker)
                voice = voice_map.get(speaker) if speaker else None
                voice = voice or dialogue_voice
                segments.append({"speaker": speaker or "speaker", "voice": voice, "text": inner})
                last_speaker = speaker or last_speaker
        return segments

    async def synthesize_paragraph(self, slug: str, paragraph_index: int) -> dict:
        book = self._resolve_slug(slug)
        if not book:
            return {"error": "book not found"}
        _meta, body = self._read_book_body(book)
        paras = _split_paragraphs(body)
        if not (0 <= paragraph_index < len(paras)):
            return {"error": "paragraph index out of range"}
        text = paras[paragraph_index]
        # Skip headings
        if text.startswith("##") and len(text) < 80:
            return {"segments": []}
        raw_segments = self._split_paragraph_segments(text, slug)
        out_segments = []
        for seg in raw_segments:
            url = await self._speak_cached(seg["text"], seg["voice"])
            if url:
                out_segments.append({**seg, "url": url})
        return {"segments": out_segments, "paragraph_index": paragraph_index}

    async def get_voice_map(self, slug: str) -> dict:
        return self.state_data.get("voice_maps", {}).get(slug, {}) or {}

    async def set_voice_map(self, slug: str, voices: dict) -> dict:
        vm = self.state_data.setdefault("voice_maps", {})
        vm[slug] = {k: v for k, v in voices.items() if isinstance(v, str)}
        self.save_state(self.state_data)
        return {"ok": True, "voices": vm[slug]}

    @web_route("POST", "/api/speak")
    async def api_speak(self, request):
        data = await request.json()
        text = (data.get("text") or "").strip()
        if not text:
            return {"error": "no text"}
        # Reader's own provider choice and local-only fallback, never the
        # system speak chain: that chain leads with a cloud voice, and this is
        # the book being read (Rule 19).
        try:
            url = await self._speak_cached(text[:2000])
        except Exception as e:
            return {"error": str(e)}
        if not url:
            return {"error": "no TTS provider available"}
        return {"audio": url, "status": "ok"}

    @web_route("GET", "/api/audio/{filename}")
    async def api_audio(self, request):
        """Serve TTS-generated audio from the shared voice-api temp dir."""
        from starlette.responses import FileResponse, JSONResponse

        from emptyos.capabilities.audio import AUDIO_DIR, AUDIO_MIME

        filename = request.path_params["filename"]
        if "/" in filename or "\\" in filename or ".." in filename:
            return JSONResponse({"error": "invalid filename"}, status_code=400)
        path = (AUDIO_DIR / filename).resolve()
        if not str(path).startswith(str(AUDIO_DIR.resolve())):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        mime = AUDIO_MIME.get(path.suffix.lower(), "application/octet-stream")
        return FileResponse(str(path), media_type=mime)

    @web_route("GET", "/api/audio-cache/{filename}")
    async def api_audio_cache(self, request):
        """Serve reader's permanent audio cache (one file per (text, voice) hash)."""
        from starlette.responses import FileResponse, JSONResponse
        filename = request.path_params["filename"]
        if "/" in filename or "\\" in filename or ".." in filename:
            return JSONResponse({"error": "invalid filename"}, status_code=400)
        path = (self._audio_dir() / filename).resolve()
        if not str(path).startswith(str(self._audio_dir().resolve())):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if not path.exists():
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(str(path), media_type="audio/mpeg")

    @web_route("POST", "/api/speak-paragraph")
    async def api_speak_paragraph(self, request):
        """Multi-voice paragraph synthesis. Returns ordered segment list."""
        data = await request.json()
        return await self.synthesize_paragraph(
            data.get("slug", ""), int(data.get("paragraph_index", 0))
        )

    @web_route("GET", "/api/voices/{slug}")
    async def api_get_voices(self, request):
        slug = request.path_params["slug"]
        voices = await self.get_voice_map(slug)
        provider = (self.setting("reader.tts_provider", "kokoro") or "kokoro").strip()
        # Per-provider voice catalogs. The dropdown swaps based on the active
        # provider so users always see voices that actually work for the engine
        # they've pinned.
        catalogs = {
            "openai-tts": [
                {"id": "alloy",   "label": "Alloy — neutral, narrator-like"},
                {"id": "echo",    "label": "Echo — warm male"},
                {"id": "fable",   "label": "Fable — UK-accented male, storyteller"},
                {"id": "onyx",    "label": "Onyx — deep male"},
                {"id": "nova",    "label": "Nova — bright female"},
                {"id": "shimmer", "label": "Shimmer — soft female"},
                {"id": "ballad",  "label": "Ballad — expressive (gpt-4o-mini-tts)"},
                {"id": "sage",    "label": "Sage — calm wise (gpt-4o-mini-tts)"},
                {"id": "ash",     "label": "Ash — neutral (gpt-4o-mini-tts)"},
                {"id": "coral",   "label": "Coral — friendly female (gpt-4o-mini-tts)"},
            ],
            "kokoro": [
                {"id": "af_heart",    "label": "Heart — US female, warm (default)"},
                {"id": "af_bella",    "label": "Bella — US female"},
                {"id": "af_nicole",   "label": "Nicole — US female"},
                {"id": "af_sarah",    "label": "Sarah — US female"},
                {"id": "am_adam",     "label": "Adam — US male"},
                {"id": "am_michael",  "label": "Michael — US male"},
                {"id": "am_eric",     "label": "Eric — US male"},
                {"id": "bf_emma",     "label": "Emma — UK female"},
                {"id": "bf_isabella", "label": "Isabella — UK female"},
                {"id": "bm_george",   "label": "George — UK male"},
                {"id": "bm_lewis",    "label": "Lewis — UK male"},
                {"id": "zf_xiaoxiao", "label": "Xiaoxiao — Mandarin female"},
                {"id": "zf_xiaoyi",   "label": "Xiaoyi — Mandarin female"},
                {"id": "zm_yunxi",    "label": "Yunxi — Mandarin male"},
                {"id": "zm_yunjian",  "label": "Yunjian — Mandarin male"},
                {"id": "jf_alpha",    "label": "Alpha — Japanese female"},
                {"id": "jm_kumo",     "label": "Kumo — Japanese male"},
            ],
            "edge-tts": [
                {"id": "en-US-AriaNeural",    "label": "Aria — US female, neutral"},
                {"id": "en-US-GuyNeural",     "label": "Guy — US male"},
                {"id": "en-US-JennyNeural",   "label": "Jenny — US female, warm"},
                {"id": "en-GB-SoniaNeural",   "label": "Sonia — UK female, mature"},
                {"id": "en-GB-RyanNeural",    "label": "Ryan — UK male"},
                {"id": "en-GB-LibbyNeural",   "label": "Libby — UK female, young"},
                {"id": "en-AU-NatashaNeural", "label": "Natasha — AU female"},
                {"id": "en-AU-WilliamNeural", "label": "William — AU male"},
                {"id": "en-IE-EmilyNeural",   "label": "Emily — IE female"},
            ],
        }
        # Defaults pre-selected for whichever provider is active
        default_pairs = {
            "openai-tts": {"narrator": "fable",      "dialogue": "onyx"},
            "kokoro":     {"narrator": "af_heart",   "dialogue": "am_adam"},
            "edge-tts":   {"narrator": "en-US-AriaNeural", "dialogue": "en-US-GuyNeural"},
            "xtts":       {"narrator": "", "dialogue": ""},
            "auto":       {"narrator": "af_heart",   "dialogue": "am_adam"},
        }
        return {
            "slug": slug,
            "voices": voices,
            "active_provider": provider,
            "defaults": default_pairs.get(provider, default_pairs["auto"]),
            "available": catalogs.get(provider, catalogs["edge-tts"] + catalogs["openai-tts"]),
        }

    @web_route("POST", "/api/voices/{slug}")
    async def api_set_voices(self, request):
        slug = request.path_params["slug"]
        data = await request.json()
        return await self.set_voice_map(slug, data.get("voices", {}))
