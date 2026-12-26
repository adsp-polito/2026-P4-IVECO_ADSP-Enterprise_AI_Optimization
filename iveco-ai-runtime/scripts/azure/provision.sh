#!/usr/bin/env bash
# Provision the real Azure services of the mock-up (IVECO Shared + Dedicated services) in the
# student subscription, using the VM's Managed Identity (Contributor on the resource group).
# Idempotent: re-running skips resources that already exist. Free tiers / cent-level SKUs only.
set -uo pipefail
cd "$(dirname "$0")/../.."
RG=rg-iveco-ai-runtime
LOC=spaincentral
SUFFIX=${SUFFIX:-$(az account show --query id -o tsv 2>/dev/null | cut -c1-6)}
KV=kv-iveco-$SUFFIX
SB=sb-iveco-$SUFFIX
LAW=law-iveco
AI=appi-iveco
TR=tr-iveco-$SUFFIX
DI=di-iveco-$SUFFIX
OUT=.azure-resources.env          # non-secret names/endpoints (gitignored)

az login --identity -o none || { echo "managed identity login failed"; exit 1; }
MI_OID=$(az vm identity show -g $RG -n IVECO-VM --query principalId -o tsv)
ok()   { printf "  %-22s %s\n" "$1" "$2"; }

echo "== providers"
for p in Microsoft.ServiceBus Microsoft.KeyVault Microsoft.CognitiveServices Microsoft.Insights Microsoft.OperationalInsights; do
  ok "$p" "$(az provider show -n $p --query registrationState -o tsv 2>&1 | tail -1)"
done

echo "== Key Vault ($KV)"
az keyvault show -n $KV -o none 2>/dev/null || \
  az keyvault create -n $KV -g $RG -l $LOC --sku standard --enable-rbac-authorization false \
     --retention-days 7 --no-self-perms -o none 2>&1 | tail -2
az keyvault set-policy -n $KV --object-id "$MI_OID" --secret-permissions get list set delete -o none 2>&1 | tail -1
ok keyvault "$(az keyvault show -n $KV --query properties.vaultUri -o tsv 2>/dev/null)"

echo "== Service Bus ($SB, Basic)"
az servicebus namespace show -n $SB -g $RG -o none 2>/dev/null || \
  az servicebus namespace create -n $SB -g $RG -l $LOC --sku Basic -o none 2>&1 | tail -2
for q in crawl-requests crawl-jobs crawl-results ingest-jobs durable-jobs eval-jobs; do
  az servicebus queue show -n $q --namespace-name $SB -g $RG -o none 2>/dev/null || \
    az servicebus queue create -n $q --namespace-name $SB -g $RG --max-delivery-count 5 \
       --lock-duration PT5M -o none 2>&1 | tail -1
done
SB_CS=$(az servicebus namespace authorization-rule keys list -g $RG --namespace-name $SB \
        -n RootManageSharedAccessKey --query primaryConnectionString -o tsv 2>/dev/null)
ok servicebus "$([ -n "$SB_CS" ] && echo ready || echo FAILED)"
# Crawler Worker: queue-scoped SAS policies only (Listen on crawl-jobs, Send on crawl-results)
qkey() {  # queue rule right -> connection string (with EntityPath)
  az servicebus queue authorization-rule show -g $RG --namespace-name $SB --queue-name "$1" -n "$2" -o none 2>/dev/null || \
    az servicebus queue authorization-rule create -g $RG --namespace-name $SB --queue-name "$1" -n "$2" --rights "$3" -o none
  az servicebus queue authorization-rule keys list -g $RG --namespace-name $SB --queue-name "$1" -n "$2" \
    --query primaryConnectionString -o tsv
}
SB_JOBS_LISTEN=$(qkey crawl-jobs worker-listen Listen)
SB_RESULTS_SEND=$(qkey crawl-results worker-send Send)
ok "worker SAS" "$([ -n "$SB_JOBS_LISTEN" ] && [ -n "$SB_RESULTS_SEND" ] && echo ready || echo FAILED)"

echo "== Log Analytics + Application Insights"
az monitor log-analytics workspace show -g $RG -n $LAW -o none 2>/dev/null || \
  az monitor log-analytics workspace create -g $RG -n $LAW -l $LOC --sku PerGB2018 --retention-time 30 -o none 2>&1 | tail -2
az monitor log-analytics workspace update -g $RG -n $LAW --quota 0.15 -o none 2>/dev/null   # daily cap 150 MB
LAW_ID=$(az monitor log-analytics workspace show -g $RG -n $LAW --query id -o tsv 2>/dev/null)
az extension add -n application-insights -y -o none 2>/dev/null
az monitor app-insights component show -g $RG --app $AI -o none 2>/dev/null || \
  az monitor app-insights component create -g $RG --app $AI -l $LOC --workspace "$LAW_ID" -o none 2>&1 | tail -2
AI_CS=$(az monitor app-insights component show -g $RG --app $AI --query connectionString -o tsv 2>/dev/null)
ok appinsights "$([ -n "$AI_CS" ] && echo ready || echo FAILED)"

echo "== Translator F0 ($TR)"
az cognitiveservices account show -n $TR -g $RG -o none 2>/dev/null || \
  az cognitiveservices account create -n $TR -g $RG -l global --kind TextTranslation --sku F0 --yes -o none 2>&1 | tail -2   # Translator is a global resource
TR_KEY=$(az cognitiveservices account keys list -n $TR -g $RG --query key1 -o tsv 2>/dev/null)
ok translator "$([ -n "$TR_KEY" ] && echo ready || echo FAILED)"

echo "== Document Intelligence F0 ($DI)  [blocked on Azure for Students: SpecialFeatureOrQuotaIdRequired -> local extractor used]"
az cognitiveservices account show -n $DI -g $RG -o none 2>/dev/null || \
  az cognitiveservices account create -n $DI -g $RG -l $LOC --kind FormRecognizer --sku F0 \
     --custom-domain $DI --yes -o none 2>&1 | tail -2
DI_KEY=$(az cognitiveservices account keys list -n $DI -g $RG --query key1 -o tsv 2>/dev/null)
DI_EP=$(az cognitiveservices account show -n $DI -g $RG --query properties.endpoint -o tsv 2>/dev/null)
ok docintelligence "$([ -n "$DI_KEY" ] && echo ready || echo FAILED)"

echo "== Table Storage"
# .env (chmod 600) is the operator's input: read here once to fill Key Vault; no container reads it.
# set -a exports AZURE_STORAGE_CONNECTION_STRING, which `az storage` reads from the environment.
set -a; . ./.env; set +a
TABLES="pipelineruns durableinstances workflowruns auditlog apikeys modelhealth"   # config/platform.yaml
for t in $TABLES; do
  az storage table create -n $t -o none 2>&1 | tail -1
done
ok tables "$TABLES"

echo "== secrets -> Key Vault"
put() {  # name value: written only if missing or changed; the value never appears on a command line
  [ -n "$2" ] || return 0
  if [ "$(az keyvault secret show --vault-name $KV -n "$1" --query value -o tsv 2>/dev/null)" = "$2" ]; then
    ok "$1" unchanged; return 0
  fi
  local f; f=$(mktemp -p /dev/shm); printf '%s' "$2" > "$f"
  az keyvault secret set --vault-name $KV -n "$1" --file "$f" --encoding utf-8 -o none 2>&1 | tail -1
  rm -f "$f"; ok "$1" stored
}
put servicebus-connection "$SB_CS"
put sb-crawl-jobs-listen "$SB_JOBS_LISTEN"
put sb-crawl-results-send "$SB_RESULTS_SEND"
put appinsights-connection "$AI_CS"
put translator-key "$TR_KEY"
put docintel-key "$DI_KEY"
for k in GEMINI_API_KEY GROQ_API_KEY LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST LITELLM_MASTER_KEY POSTGRES_PASSWORD AZURE_STORAGE_CONNECTION_STRING; do
  put "$(echo $k | tr '[:upper:]_' '[:lower:]-')" "${!k}"
done

cat > $OUT <<EOF
AZURE_RG=$RG
AZURE_LOCATION=$LOC
KEY_VAULT_NAME=$KV
SERVICEBUS_NAMESPACE=$SB
APPINSIGHTS_NAME=$AI
TRANSLATOR_NAME=$TR
TRANSLATOR_REGION=global
DOCINTEL_NAME=$DI
DOCINTEL_ENDPOINT=$DI_EP
EOF
echo "== written $OUT"
