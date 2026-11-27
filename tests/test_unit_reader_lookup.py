"""Reader's word lookup reaches the user's saved entry on a cold boot.

`dictionary` is an optional dependency of reader, so nothing loads it before
reader does. `lookup_word` used to probe only `kernel.apps.instances`, so the
first lookup after a boot skipped the saved vault copy and paid for a fresh
(possibly cloud) lookup. These drive `lookup_word` with a fake kernel whose
dictionary is not yet loaded.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from helpers import load_app_module

reader = load_app_module("reader", "app")


class _Dict:
    def __init__(self):
        self.fresh = 0

    async def _read_vault_word(self, word):
        return {"word": word, "definition": "saved"}

    def _vault_as_lookup(self, existing):
        return {"word": existing["word"], "definition": existing["definition"]}

    async def lookup(self, word):
        self.fresh += 1
        return {"word": word, "definition": "fresh"}


class _Apps:
    def __init__(self, dict_app):
        self.instances = {}
        self._dict = dict_app
        self.loaded = []

    async def load(self, app_id):
        self.loaded.append(app_id)
        if self._dict is None:
            raise KeyError(f"App not found: {app_id}")
        self.instances[app_id] = self._dict
        return self._dict


def _fake(apps):
    fake = SimpleNamespace(kernel=SimpleNamespace(apps=apps))

    async def call_app(app_id, method, **kw):
        inst = apps.instances.get(app_id) or await apps.load(app_id)
        return await getattr(inst, method)(**kw)

    fake.call_app = call_app
    return fake


def test_a_cold_boot_lookup_returns_the_saved_entry():
    d = _Dict()
    apps = _Apps(d)
    res = asyncio.run(reader.ReaderApp.lookup_word(_fake(apps), "serene"))
    assert res["cached"] is True and res["definition"] == "saved"
    assert apps.loaded == ["dictionary"] and d.fresh == 0


def test_an_absent_dictionary_answers_in_band():
    res = asyncio.run(reader.ReaderApp.lookup_word(_fake(_Apps(None)), "serene"))
    assert "dictionary not available" in res["error"]
