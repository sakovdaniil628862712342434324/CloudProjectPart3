"""Read-side cache: HTTP handlers fetch precomputed JSON blobs, never recompute.

Two layers: a warm in-process dict keyed by cache version (so repeat calls skip even the blob read),
and the blob cache itself written by pipeline.rebuild() when All_Diets.csv changes. meta.cache reports
"memory" (warm dict), "blob" (JSON blob fetch) or "rebuild" (cold: no cache existed, built once inline).
"""
import json
import threading
import time

from azure.storage.blob import BlobServiceClient

import pipeline

_lock = threading.Lock()
_warm = {"version": None, "manifest": None, "payloads": {}}


def _container(cfg):
	if not cfg["connection"]:
		raise RuntimeError("no storage connection configured (set DIETS_STORAGE_CONNECTION)")
	return BlobServiceClient.from_connection_string(cfg["connection"]).get_container_client(cfg["cache_container"])


def _read_json(container, key):
	return json.loads(container.get_blob_client(key).download_blob().readall())


def current_manifest(cfg=None):
	"""Manifest of the newest built cache version; rebuild once if the cache container is empty."""
	cfg = cfg or pipeline.settings()
	container = _container(cfg)
	try:
		pointer = _read_json(container, "current.json")
		return _read_json(container, f"{pointer['version']}/manifest.json"), "blob"
	except Exception:
		return pipeline.rebuild(cfg), "rebuild"  # first deploy before the trigger fired: build once, still only on change


def load(kind, cfg=None, **params):
	"""Return (payload, manifest, cache_layer, load_ms). kind: insights|clusters|recipes."""
	cfg = cfg or pipeline.settings()
	started = time.perf_counter()
	with _lock:
		manifest, layer = current_manifest(cfg)
		version = manifest["version"]
		if _warm["version"] != version:
			_warm.update(version=version, manifest=manifest, payloads={})
			layer = "blob" if layer == "blob" else layer
		if kind == "insights":
			diet = params.get("diet") or "all"
			if diet != "all" and diet not in manifest["dietTypes"]:
				raise LookupError(f"unknown diet type '{diet}'")
			key = f"insights_{diet}"
		elif kind == "clusters":
			diet = params.get("diet") or "all"
			k = params.get("k", 3)
			if diet != "all" and diet not in manifest["dietTypes"]:
				raise LookupError(f"unknown diet type '{diet}'")
			if {"diet": diet, "k": k} not in manifest["clusters"]:
				raise LookupError(f"need at least {k} recipes to build {k} clusters")
			key = f"clusters_{diet}_{k}"
		elif kind == "recipes":
			key = "recipes"
		else:
			raise ValueError(f"unknown cache kind '{kind}'")
		if key in _warm["payloads"]:
			return _warm["payloads"][key], manifest, "memory", round((time.perf_counter() - started) * 1000, 1)
		payload = _read_json(_container(cfg), f"{version}/{key}.json" if kind != "recipes" else manifest["recipesBlob"])
		_warm["payloads"][key] = payload
		return payload, manifest, layer, round((time.perf_counter() - started) * 1000, 1)


def describe(manifest, load_ms, layer):
	src = manifest["source"]
	return {"storageAccount": manifest["storageAccount"], "container": src["container"], "blob": src["blob"], "etag": src["etag"], "blobLastModified": src["lastModified"], "sizeBytes": src["sizeBytes"], "rawRows": src["rawRows"], "cleanRows": manifest["cleanRows"], "cacheVersion": manifest["version"], "cacheBuiltAt": manifest["builtAt"], "cacheBuildMs": manifest["buildMs"], "blobLoadMs": load_ms, "cacheLayer": layer, }


def reset():
	with _lock:
		_warm.update(version=None, manifest=None, payloads={})
