#!/bin/bash
# Upload a version of All_Diets.csv to blob storage; the Event Grid blob trigger rebuilds the cache once.
# Usage: bash infra/upload-dataset.sh <csv-file> [storage-account] [resource-group]
# Demo: upload data/All_Diets_v2.csv, watch /api/health cacheVersion change, all later requests hit cache.
set -euo pipefail
FILE="${1:?usage: upload-dataset.sh <csv-file> [storage-account] [resource-group]}"
STORAGE="${2:-}"
RG="${3:-phase3-rg}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "$STORAGE" ]]; then
	STORAGE=$(python3 -c "import json; print(json.load(open('$ROOT/infra/deployment-outputs.json'))['storageAccount'])")
fi
CONN=$(az storage account show-connection-string --name "$STORAGE" --resource-group "$RG" --query connectionString -o tsv)
date -u +%Y-%m-%dT%H:%M:%SZ
az storage blob upload --container-name datasets --name All_Diets.csv --file "$FILE" --content-type text/csv --overwrite true --connection-string "$CONN" -o none
echo "uploaded $FILE -> $STORAGE/datasets/All_Diets.csv (blob trigger will rebuild the cache once)"
