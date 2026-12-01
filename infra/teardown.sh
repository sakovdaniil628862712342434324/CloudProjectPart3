#!/bin/bash
# CPSY 300 Phase 3: delete every cloud resource created by deploy.sh (the whole resource group).
# Usage: bash infra/teardown.sh [--resource-group NAME] [--yes]
set -euo pipefail
RG="phase3-rg"
ASSUME_YES=0
while [[ $# -gt 0 ]]; do
	case "$1" in
		--resource-group) RG="$2"; shift 2 ;;
		--yes) ASSUME_YES=1; shift ;;
		*) echo "unknown option $1" >&2; exit 1 ;;
	esac
done
az group show --name "$RG" -o none 2>/dev/null || { echo "resource group $RG does not exist, nothing to clean up"; exit 0; }
echo "This deletes resource group $RG and ALL resources inside it:"
az resource list --resource-group "$RG" --query '[].{name:name,type:type}' -o table
if [[ $ASSUME_YES != 1 ]]; then
	read -r -p "Type the resource group name to confirm: " CONFIRM
	[[ "$CONFIRM" == "$RG" ]] || { echo "aborted"; exit 1; }
fi
az group delete --name "$RG" --yes --no-wait
echo "deletion of $RG started (async). Verify with: az group show --name $RG"
