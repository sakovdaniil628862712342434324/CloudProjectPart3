"""Blob-backed cache for Phase 3: cleaning and result calculation happen ONLY when All_Diets.csv changes.

The blob trigger (function_app.py) calls pipeline.rebuild() on every source change. rebuild() cleans the
raw CSV once, writes the cleaned CSV back to blob storage, precomputes every visualization payload
(insights per diet, clusters per diet per k) and stores them as JSON blobs under a version prefix keyed
by the source blob's etag. HTTP handlers read those JSON blobs (cache.py) and never recompute.

App settings (environment variables):
  DIETS_STORAGE_CONNECTION  connection string of the dataset storage account (falls back to AzureWebJobsStorage)
  DIETS_CONTAINER           source container, default "datasets"
  DIETS_BLOB                source blob, default "All_Diets.csv"
  DIETS_CACHE_CONTAINER     container for cleaned CSV + precomputed JSON, default "cache"
"""
import hashlib
import io
import json
import os
import time
from datetime import datetime, timezone

import pandas as pd
from azure.storage.blob import BlobServiceClient, ContentSettings

import analysis


def settings():
	return {"connection": os.environ.get("DIETS_STORAGE_CONNECTION") or os.environ.get("AzureWebJobsStorage", ""), "container": os.environ.get("DIETS_CONTAINER", "datasets"), "blob": os.environ.get("DIETS_BLOB", "All_Diets.csv"), "cache_container": os.environ.get("DIETS_CACHE_CONTAINER", "cache"), }


def _service(cfg):
	if not cfg["connection"]:
		raise RuntimeError("no storage connection configured (set DIETS_STORAGE_CONNECTION)")
	return BlobServiceClient.from_connection_string(cfg["connection"])


def _account_name(connection):
	if connection.strip().lower() == "usedevelopmentstorage=true":
		return "devstoreaccount1 (Azurite)"
	parts = dict(p.split("=", 1) for p in connection.split(";") if "=" in p)
	return parts.get("AccountName", "unknown")


def version_key(etag, last_modified, size):
	"""Stable cache prefix for one exact version of the source blob."""
	raw = f"{etag}|{last_modified.isoformat() if last_modified else ''}|{size}"
	return hashlib.sha256(raw.encode()).hexdigest()[:16]


def source_properties(cfg=None):
	cfg = cfg or settings()
	return _service(cfg).get_blob_client(cfg["container"], cfg["blob"]).get_blob_properties()


def rebuild(cfg=None, log=None):
	"""Clean + precompute once for the current source blob version. Idempotent: skips if manifest exists.

Returns the manifest dict. This is the ONLY place analysis.clean/insights/clusters run in production.
	"""
	cfg = cfg or settings()
	log = log or (lambda msg: None)
	service = _service(cfg)
	source = service.get_blob_client(cfg["container"], cfg["blob"])
	props = source.get_blob_properties()
	version = version_key(props.etag, props.last_modified, props.size)
	cache = service.get_container_client(cfg["cache_container"])
	if not cache.exists():
		cache.create_container()  # private by default: no public access
	manifest_blob = cache.get_blob_client(f"{version}/manifest.json")
	if manifest_blob.exists():
		log(f"cache version {version} already built, skipping")
		return json.loads(manifest_blob.download_blob().readall())
	started = time.perf_counter()
	raw = pd.read_csv(io.BytesIO(source.download_blob().readall()))
	df = analysis.clean(raw)
	log(f"cleaned {len(raw)} raw rows -> {len(df)} rows")
	clean_csv = df.to_csv(index=False).encode("utf-8")
	cache.get_blob_client(f"{version}/All_Diets_clean.csv").upload_blob(clean_csv, overwrite=True, content_settings=ContentSettings(content_type="text/csv"))
	diets = analysis.diet_types(df)
	insights_keys, cluster_keys = [], []
	for diet in ["all"] + diets:
		d = None if diet == "all" else diet
		payload = analysis.insights(df, d)
		payload["dietTypes"] = diets
		key = f"{version}/insights_{diet}.json"
		cache.get_blob_client(key).upload_blob(json.dumps(payload, allow_nan=False).encode(), overwrite=True, content_settings=ContentSettings(content_type="application/json"))
		insights_keys.append(diet)
		for k in range(2, 7):
			if len(analysis.filter_diet(df, d)) < k:
				continue
			key = f"{version}/clusters_{diet}_{k}.json"
			cache.get_blob_client(key).upload_blob(json.dumps(analysis.clusters(df, k, d), allow_nan=False).encode(), overwrite=True, content_settings=ContentSettings(content_type="application/json"))
			cluster_keys.append({"diet": diet, "k": k})
	records = df.rename(columns=analysis.MACRO_KEYS)[["Recipe_name", "Diet_type", "Cuisine_type", "protein", "carbs", "fat", "Protein_to_Carbs_ratio", "Carbs_to_Fat_ratio"]].to_json(orient="records")
	cache.get_blob_client(f"{version}/recipes.json").upload_blob(records.encode(), overwrite=True, content_settings=ContentSettings(content_type="application/json"))
	manifest = {"version": version, "builtAt": datetime.now(timezone.utc).isoformat(), "buildMs": round((time.perf_counter() - started) * 1000, 1), "storageAccount": _account_name(cfg["connection"]), "source": {"container": cfg["container"], "blob": cfg["blob"], "etag": props.etag, "lastModified": props.last_modified.isoformat() if props.last_modified else None, "sizeBytes": props.size, "rawRows": int(len(raw))}, "cleanRows": int(len(df)), "cleanBlob": f"{version}/All_Diets_clean.csv", "recipesBlob": f"{version}/recipes.json", "dietTypes": diets, "insights": insights_keys, "clusters": cluster_keys, }
	manifest_blob.upload_blob(json.dumps(manifest).encode(), overwrite=True, content_settings=ContentSettings(content_type="application/json"))
	cache.get_blob_client("current.json").upload_blob(json.dumps({"version": version}).encode(), overwrite=True, content_settings=ContentSettings(content_type="application/json"))
	log(f"cache version {version} built in {manifest['buildMs']} ms ({len(insights_keys)} insights, {len(cluster_keys)} cluster payloads)")
	return manifest
