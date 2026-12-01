"""Pipeline + cache: cleaning and calculation run once per source version, requests only read cache."""
import json

import pandas as pd
import pytest

import cache
import pipeline
from fakeblob import FakeBlobServiceClient, FakeStore

CSV = pipeline  # module alias keeps monkeypatch targets obvious


@pytest.fixture
def store(monkeypatch, small_raw):
	import io

	buf = io.StringIO()
	small_raw.to_csv(buf, index=False)
	s = FakeStore()
	s.put_source(buf.getvalue().encode())
	monkeypatch.setenv("DIETS_STORAGE_CONNECTION", "AccountName=fake;AccountKey=x")
	monkeypatch.setattr(pipeline.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	monkeypatch.setattr(cache.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	cache.reset()
	return s


def test_rebuild_writes_clean_csv_and_all_payloads(store):
	manifest = pipeline.rebuild()
	assert manifest["cleanRows"] == 6
	assert ("cache", manifest["cleanBlob"]) in store.blobs
	assert ("cache", manifest["recipesBlob"]) in store.blobs
	for diet in ["all", "keto", "paleo", "vegan"]:
		assert ("cache", f"{manifest['version']}/insights_{diet}.json") in store.blobs
	assert ("cache", "current.json") in store.blobs
	clean = pd.read_csv(__import__("io").BytesIO(store.blobs[("cache", manifest["cleanBlob"])][0]))
	assert list(clean["Diet_type"].unique()) == ["vegan", "keto", "paleo"]
	json.loads(store.blobs[("cache", manifest["recipesBlob"])][0])


def test_rebuild_is_idempotent_for_same_version(store):
	first = pipeline.rebuild()
	uploads = store.uploads
	second = pipeline.rebuild()
	assert first["version"] == second["version"]
	assert store.uploads == uploads  # nothing rewritten: cleaning ran exactly once


def test_new_source_version_rebuilds(store, small_raw):
	first = pipeline.rebuild()
	changed = small_raw.copy()
	changed.loc[0, "Protein(g)"] = 99.0
	import io

	buf = io.StringIO()
	changed.to_csv(buf, index=False)
	store.put_source(buf.getvalue().encode())
	second = pipeline.rebuild()
	assert second["version"] != first["version"]
	payload = json.loads(store.blobs[("cache", f"{second['version']}/insights_vegan.json")][0])
	assert payload["summary"]["recipes"] == 2


def test_cache_load_serves_precomputed_without_recompute(store, monkeypatch):
	pipeline.rebuild()

	def boom(*a, **k):
		raise AssertionError("HTTP path must never clean or compute")

	monkeypatch.setattr(pipeline.analysis, "clean", boom)
	monkeypatch.setattr(pipeline.analysis, "insights", boom)
	monkeypatch.setattr(pipeline.analysis, "clusters", boom)
	payload, manifest, layer, _ = cache.load("insights", diet="all")
	assert payload["summary"]["recipes"] == 6
	assert layer == "blob"
	payload2, _, layer2, _ = cache.load("insights", diet="all")
	assert payload2 == payload and layer2 == "memory"
	recs, _, _, _ = cache.load("recipes")
	assert len(recs) == 6
	cl, _, _, _ = cache.load("clusters", diet="all", k=2)
	assert cl["k"] == 2


def test_cache_unknown_diet_and_small_k_raise(store):
	pipeline.rebuild()
	with pytest.raises(LookupError):
		cache.load("insights", diet="carnivore")
	with pytest.raises(LookupError):
		cache.load("clusters", diet="keto", k=6)  # keto has 2 recipes in the small fixture


def test_cold_cache_rebuilds_once(store, monkeypatch):
	manifest = pipeline.rebuild()
	cache.reset()
	store.blobs = {k: v for k, v in store.blobs.items() if k[0] != "cache"}  # simulate empty cache container
	payload, manifest2, layer, _ = cache.load("insights")
	assert layer == "rebuild"
	assert manifest2["version"] == manifest["version"]
	assert payload["summary"]["recipes"] == 6
