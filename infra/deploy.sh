#!/bin/bash
# CPSY 300 Phase 3: provision + deploy everything to Azure from Linux (VPS). Idempotent, safe to re-run.
# Usage: bash infra/deploy.sh [--resource-group NAME] [--location canadacentral] [--prefix daniilp3] [--skip-frontend] [--allow-local-dev]
# Requires: az login (VPS), zip, python3 (for the deterministic suffix). GitHub OAuth secrets are read from
# infra/oauth.env (GITHUB_CLIENT_ID=... GITHUB_CLIENT_SECRET=...) if present; never commit that file.
set -euo pipefail

RG="phase3-rg"
LOCATION="canadacentral"
PREFIX="daniilp3"
SKIP_FRONTEND=0
ALLOW_LOCAL_DEV=0
while [[ $# -gt 0 ]]; do
	case "$1" in
		--resource-group) RG="$2"; shift 2 ;;
		--location) LOCATION="$2"; shift 2 ;;
		--prefix) PREFIX="$2"; shift 2 ;;
		--skip-frontend) SKIP_FRONTEND=1; shift ;;
		--allow-local-dev) ALLOW_LOCAL_DEV=1; shift ;;
		*) echo "unknown option $1" >&2; exit 1 ;;
	esac
done

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
step() { printf '\n==> %s\n' "$1"; }
azq() { az "$@" --query "$QUERY" -o tsv; }

step "Checking Azure sign-in"
az account show -o none || { echo "run az login first" >&2; exit 1; }
SUB=$(az account show --query id -o tsv)
SUFFIX=$(python3 -c "import hashlib,sys; print(hashlib.sha256(('$SUB/$RG').encode()).hexdigest()[:6])")
STORAGE="${PREFIX}st${SUFFIX}"
FUNC="${PREFIX}-func-${SUFFIX}"
WEB="${PREFIX}-web-${SUFFIX}"
PLAN="${PREFIX}-webplan-${SUFFIX}"
COSMOS="${PREFIX}-users-${SUFFIX}"
CONTAINER="datasets"
CACHE_CONTAINER="cache"
BLOB="All_Diets.csv"
TAGS=(project=nutritional-insights phase=3 course=CPSY300)
echo "RG: $RG ($LOCATION)  storage: $STORAGE  func: $FUNC  web: $WEB  cosmos: $COSMOS"

step "Resource providers"
for ns in Microsoft.Web Microsoft.Storage Microsoft.Insights Microsoft.OperationalInsights Microsoft.DocumentDB Microsoft.EventGrid; do
	state=$(az provider show --namespace "$ns" --query registrationState -o tsv)
	[[ "$state" == "Registered" ]] || az provider register --namespace "$ns" --wait -o none
done

step "1. Resource group"
az group create --name "$RG" --location "$LOCATION" --tags "${TAGS[@]}" -o none

step "2. Storage account + private containers + dataset upload"
if ! az storage account show --name "$STORAGE" --resource-group "$RG" -o none 2>/dev/null; then
	az storage account create --name "$STORAGE" --resource-group "$RG" --location "$LOCATION" --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 --https-only true --allow-blob-public-access false --tags "${TAGS[@]}" -o none
fi
CONN=$(az storage account show-connection-string --name "$STORAGE" --resource-group "$RG" --query connectionString -o tsv)
az storage container create --name "$CONTAINER" --connection-string "$CONN" --public-access off -o none
az storage container create --name "$CACHE_CONTAINER" --connection-string "$CONN" --public-access off -o none
az storage blob upload --container-name "$CONTAINER" --name "$BLOB" --file "$ROOT/data/All_Diets.csv" --content-type text/csv --overwrite true --connection-string "$CONN" -o none
echo "uploaded data/All_Diets.csv -> $STORAGE/$CONTAINER/$BLOB"

step "3. Cosmos DB (serverless, encrypted at rest) for user profiles"
if ! az cosmosdb show --name "$COSMOS" --resource-group "$RG" -o none 2>/dev/null; then
	# Cosmos capacity is region-limited on Azure for Students; fall back through the policy-allowed regions.
	COSMOS_REGIONS=("$LOCATION" centralus westus northcentralus belgiumcentral)
	for REGION in "${COSMOS_REGIONS[@]}"; do
		if az cosmosdb create --name "$COSMOS" --resource-group "$RG" --locations regionName="$REGION" failoverPriority=0 isZoneRedundant=False --capabilities EnableServerless --default-consistency-level Session --tags "${TAGS[@]}" -o none; then
			echo "Cosmos DB provisioned in $REGION"
			break
		fi
		echo "Cosmos DB creation failed in $REGION; removing failed account and trying next region" >&2
		az cosmosdb delete --name "$COSMOS" --resource-group "$RG" --yes -o none 2>/dev/null || true
		[[ "$REGION" == "${COSMOS_REGIONS[-1]}" ]] && { echo "Cosmos DB creation failed in all allowed regions" >&2; exit 1; }
	done
fi
az cosmosdb sql database create --account-name "$COSMOS" --resource-group "$RG" --name nutritionalinsights -o none
az cosmosdb sql container create --account-name "$COSMOS" --resource-group "$RG" --database-name nutritionalinsights --name users --partition-key-path /email -o none
COSMOS_CONN=$(az cosmosdb keys list --name "$COSMOS" --resource-group "$RG" --type connection-strings --query 'connectionStrings[0].connectionString' -o tsv)

step "4. Function App (Flex Consumption, Python 3.13)"
if ! az functionapp show --name "$FUNC" --resource-group "$RG" -o none 2>/dev/null; then
	az functionapp create --name "$FUNC" --resource-group "$RG" --storage-account "$STORAGE" --flexconsumption-location "$LOCATION" --runtime python --runtime-version 3.13 --tags "${TAGS[@]}" -o none
fi
FUNC_HOST=$(az functionapp show --name "$FUNC" --resource-group "$RG" --query properties.defaultHostName -o tsv)
[[ -n "$FUNC_HOST" ]] || { echo "could not resolve function app hostname" >&2; exit 1; } # guard: empty host would poison OAUTH_REDIRECT_BASE (https:///api)
API_BASE="https://$FUNC_HOST/api"

step "5. App settings"
SETTINGS=("DIETS_STORAGE_CONNECTION=$CONN" "DIETS_CONTAINER=$CONTAINER" "DIETS_BLOB=$BLOB" "DIETS_CACHE_CONTAINER=$CACHE_CONTAINER" "USERS_COSMOS_CONNECTION=$COSMOS_CONN" "USERS_COSMOS_DATABASE=nutritionalinsights" "USERS_COSMOS_CONTAINER=users" "OAUTH_REDIRECT_BASE=$API_BASE")
if [[ -f "$ROOT/infra/oauth.env" ]]; then
	source "$ROOT/infra/oauth.env"
	SETTINGS+=("GITHUB_CLIENT_ID=${GITHUB_CLIENT_ID:-}" "GITHUB_CLIENT_SECRET=${GITHUB_CLIENT_SECRET:-}" "GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID:-}" "GOOGLE_CLIENT_SECRET=${GOOGLE_CLIENT_SECRET:-}")
	echo "OAuth settings loaded from infra/oauth.env (GitHub and/or Google)"
else
	echo "NOTE: infra/oauth.env not found; GitHub/Google login stay disabled until it is added and deploy re-run"
fi
az functionapp config appsettings set --name "$FUNC" --resource-group "$RG" --settings "${SETTINGS[@]}" -o none

step "6. Deploy function code (remote build)"
STAGING=$(mktemp -d)
cp "$ROOT/backend/function_app.py" "$ROOT/backend/analysis.py" "$ROOT/backend/pipeline.py" "$ROOT/backend/cache.py" "$ROOT/backend/query.py" "$ROOT/backend/users.py" "$ROOT/backend/oauth.py" "$ROOT/backend/twofactor.py" "$ROOT/backend/host.json" "$ROOT/backend/requirements.txt" "$STAGING/"
(cd "$STAGING" && zip -qr "$STAGING.zip" .)
az functionapp deployment source config-zip --name "$FUNC" --resource-group "$RG" --src "$STAGING.zip" --build-remote true --timeout 900 -o none
rm -rf "$STAGING" "$STAGING.zip"

step "7. Event Grid subscription: blob trigger fires only on All_Diets.csv changes"
BLOB_KEY=$(az functionapp keys list --name "$FUNC" --resource-group "$RG" --query 'systemKeys.blobs_extension' -o tsv)
STORAGE_ID=$(az storage account show --name "$STORAGE" --resource-group "$RG" --query id -o tsv)
WEBHOOK="https://$FUNC_HOST/runtime/webhooks/blobs?functionName=Host.Functions.rebuild_cache&code=$BLOB_KEY"
if az eventgrid event-subscription show --name "${PREFIX}-blob-created" --source-resource-id "$STORAGE_ID" -o none 2>/dev/null; then
	az eventgrid event-subscription update --name "${PREFIX}-blob-created" --source-resource-id "$STORAGE_ID" --endpoint "$WEBHOOK" -o none
else
	az eventgrid event-subscription create --name "${PREFIX}-blob-created" --source-resource-id "$STORAGE_ID" --endpoint "$WEBHOOK" --endpoint-type webhook --included-event-types Microsoft.Storage.BlobCreated --subject-begins-with "/blobServices/default/containers/$CONTAINER/blobs/$BLOB" -o none
fi

step "8. Wait for health + first cache build"
# Event-based triggers never fire for pre-existing blobs: re-upload once AFTER the subscription exists
# so the very first deploy also gets a trigger-built cache (idempotent per etag afterwards).
az storage blob upload --container-name "$CONTAINER" --name "$BLOB" --file "$ROOT/data/All_Diets.csv" --content-type text/csv --overwrite true --connection-string "$CONN" -o none
for i in $(seq 1 36); do
	HEALTH=$(curl -sS --max-time 60 "$API_BASE/health" || true)
	if echo "$HEALTH" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get('blobReachable') and d.get('cacheVersion') else 1)" 2>/dev/null; then
		echo "$HEALTH" | python3 -m json.tool
		break
	fi
	[[ $i == 36 ]] && { echo "health never became ready: $HEALTH" >&2; exit 1; }
	sleep 10
done

if [[ $SKIP_FRONTEND == 0 ]]; then
	step "9. App Service F1 (Windows IIS static host, same as Phase 2)"
	if ! az appservice plan show --name "$PLAN" --resource-group "$RG" -o none 2>/dev/null; then
		# F1 quota is region-limited on Azure for Students; fall back through the policy-allowed regions.
		for REGION in "$LOCATION" centralus westus northcentralus belgiumcentral; do
			if az appservice plan create --name "$PLAN" --resource-group "$RG" --location "$REGION" --sku F1 --is-linux false --tags "${TAGS[@]}" -o none; then
				echo "App Service plan provisioned in $REGION"
				break
			fi
			echo "F1 plan creation failed in $REGION; trying next region" >&2
			[[ "$REGION" == belgiumcentral ]] && { echo "F1 plan creation failed in all allowed regions" >&2; exit 1; }
		done
	fi
	if ! az webapp show --name "$WEB" --resource-group "$RG" -o none 2>/dev/null; then
		az webapp create --name "$WEB" --resource-group "$RG" --plan "$PLAN" --tags "${TAGS[@]}" -o none
	fi
	az webapp update --name "$WEB" --resource-group "$RG" --https-only true -o none
	az webapp config set --name "$WEB" --resource-group "$RG" --ftps-state Disabled --min-tls-version 1.2 --http20-enabled true -o none
	WEB_HOST=$(az webapp show --name "$WEB" --resource-group "$RG" --query defaultHostName -o tsv)

	step "10. CORS + dashboard URL + config.js"
	ORIGINS=("https://$WEB_HOST")
	[[ $ALLOW_LOCAL_DEV == 1 ]] && ORIGINS+=("http://localhost:4280" "http://127.0.0.1:4280" "http://107.174.95.31:4280")
	az functionapp cors add --name "$FUNC" --resource-group "$RG" --allowed-origins "${ORIGINS[@]}" -o none
	az functionapp config appsettings set --name "$FUNC" --resource-group "$RG" --settings "DASHBOARD_URL=https://$WEB_HOST" -o none
	cat > "$ROOT/frontend/js/config.js" <<EOF
// Base URL of the Azure Function API (must end in /api). Written by infra/deploy.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ).
// For a quick test against another backend, add ?api=<url> to the page address.
window.APP_CONFIG = {
    apiBaseUrl: "$API_BASE"
};
EOF
	SITE_ZIP=$(mktemp).zip
	(cd "$ROOT/frontend" && zip -qr "$SITE_ZIP" .)
	az webapp deploy --name "$WEB" --resource-group "$RG" --src-path "$SITE_ZIP" --type zip --clean true -o none
	rm -f "$SITE_ZIP"
fi

step "11. Outputs"
python3 - "$ROOT/infra/deployment-outputs.json" <<EOF
import json, sys
from datetime import datetime, timezone
out = {"deployedAt": datetime.now(timezone.utc).isoformat(), "resourceGroup": "$RG", "location": "$LOCATION", "storageAccount": "$STORAGE", "datasetBlob": "$CONTAINER/$BLOB", "cacheContainer": "$CACHE_CONTAINER", "cosmosAccount": "$COSMOS", "functionApp": "$FUNC", "functionApiUrl": "$API_BASE", "healthUrl": "$API_BASE/health", "dashboardUrl": "https://${WEB_HOST:-}" if "${WEB_HOST:-}" else None}
json.dump(out, open(sys.argv[1], "w"), indent=2)
print(json.dumps(out, indent=2))
EOF
step "Done"
