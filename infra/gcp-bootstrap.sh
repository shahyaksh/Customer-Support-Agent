#!/usr/bin/env bash
# One-time Google Cloud setup for the CI/CD workflow. Run it once, locally, after `gcloud auth login`:
#
#   PROJECT=<your-gcp-project-id> ./infra/gcp-bootstrap.sh
#
# It reads GOOGLE_API_KEY, DEEPGRAM_API_KEY (optional GROQ_API_KEY) and NEON_DATABASE_URL /
# NEON_DATABASE_URL_DIRECT from the repo's .env (values are never printed), then:
#   • enables the APIs and creates an Artifact Registry repo that keeps the 3 newest images
#   • creates a runtime service account (reads the secrets) and a deploy service account for GitHub Actions
#   • sets up Workload Identity Federation, so the workflow gets short-lived Google credentials for this repo's
#     main branch only: no long-lived key exists anywhere
#   • stores the keys in Secret Manager, one active version each
#   • writes the GitHub variables and the secret the workflow needs (with gh)
# Safe to re-run: existing resources are reused and secrets get a fresh single version.
set -euo pipefail

: "${PROJECT:?set PROJECT to your Google Cloud project id}"
REGION="${REGION:-us-east5}"  # Columbus, Ohio: next to Neon's AWS us-east-2; North America egress is in the free tier
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"
REPO_SLUG="${GITHUB_REPOSITORY:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
RUNTIME_SA="support-runtime@$PROJECT.iam.gserviceaccount.com"
DEPLOY_SA="github-deployer@$PROJECT.iam.gserviceaccount.com"
POOL=github
PROVIDER=github-actions

env_value() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- || true; }

gcloud config set project "$PROJECT" >/dev/null
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"

echo "▶ APIs"
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
  iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

echo "▶ Artifact Registry (Always Free: 0.5 GB, so only the 3 newest images are kept)"
gcloud artifacts repositories describe support --location "$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create support --repository-format docker --location "$REGION" \
    --description "Customer support agent images"
POLICY="$(mktemp)"
cat > "$POLICY" <<'JSON'
[
  {"name": "keep-newest", "action": {"type": "Keep"}, "mostRecentVersions": {"keepCount": 3}},
  {"name": "delete-the-rest", "action": {"type": "Delete"}, "condition": {"tagState": "any", "olderThan": "1d"}}
]
JSON
gcloud artifacts repositories set-cleanup-policies support --location "$REGION" --policy "$POLICY" --no-dry-run >/dev/null
rm -f "$POLICY"

echo "▶ Service accounts"
gcloud iam service-accounts describe "$RUNTIME_SA" >/dev/null 2>&1 ||
  gcloud iam service-accounts create support-runtime --display-name "Support agent (Cloud Run runtime)"
gcloud iam service-accounts describe "$DEPLOY_SA" >/dev/null 2>&1 ||
  gcloud iam service-accounts create github-deployer --display-name "GitHub Actions deployer"
for role in roles/run.admin roles/artifactregistry.writer; do
  gcloud projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$DEPLOY_SA" --role "$role" \
    --condition None >/dev/null
done
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" --member "serviceAccount:$DEPLOY_SA" \
  --role roles/iam.serviceAccountUser >/dev/null

echo "▶ Workload Identity Federation for $REPO_SLUG (main branch only)"
gcloud iam workload-identity-pools describe "$POOL" --location global >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools create "$POOL" --location global --display-name "GitHub Actions"
gcloud iam workload-identity-pools providers describe "$PROVIDER" --location global \
  --workload-identity-pool "$POOL" >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --location global \
    --workload-identity-pool "$POOL" --display-name "GitHub Actions" \
    --issuer-uri "https://token.actions.githubusercontent.com" \
    --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition "assertion.repository == '$REPO_SLUG' && assertion.ref == 'refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA" --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/attribute.repository/$REPO_SLUG" \
  >/dev/null

echo "▶ Secret Manager (Always Free: 6 active versions, so each secret keeps one)"
SECRETS=""
put_secret() {  # env name, secret name, value
  local env_name="$1" name="$2" value="$3"
  [ -n "$value" ] || { echo "  - $env_name not set in .env, skipped"; return 0; }
  gcloud secrets describe "$name" >/dev/null 2>&1 ||
    gcloud secrets create "$name" --replication-policy automatic >/dev/null
  printf %s "$value" | gcloud secrets versions add "$name" --data-file=- >/dev/null
  for old in $(gcloud secrets versions list "$name" --filter "state=ENABLED" --sort-by "~createTime" \
                 --format "value(name.basename())" | tail -n +2); do
    gcloud secrets versions destroy "$old" --secret "$name" --quiet >/dev/null
  done
  gcloud secrets add-iam-policy-binding "$name" --member "serviceAccount:$RUNTIME_SA" \
    --role roles/secretmanager.secretAccessor >/dev/null
  SECRETS="${SECRETS:+$SECRETS,}$env_name=$name:latest"
  echo "  ✓ $env_name"
}
put_secret GOOGLE_API_KEY google-api-key "$(env_value GOOGLE_API_KEY)"
put_secret DEEPGRAM_API_KEY deepgram-api-key "$(env_value DEEPGRAM_API_KEY)"
put_secret DATABASE_URL database-url "$(env_value NEON_DATABASE_URL)"
put_secret GROQ_API_KEY groq-api-key "$(env_value GROQ_API_KEY)"

echo "▶ GitHub variables and secret for $REPO_SLUG"
gh variable set GCP_PROJECT_ID --body "$PROJECT"
gh variable set GCP_REGION --body "$REGION"
gh variable set GCP_WIF_PROVIDER --body "projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/providers/$PROVIDER"
gh variable set GCP_DEPLOY_SA --body "$DEPLOY_SA"
gh variable set GCP_RUNTIME_SA --body "$RUNTIME_SA"
gh variable set GCP_SECRETS --body "$SECRETS"
gh variable list --json name -q '.[].name' | grep -qx MIN_INSTANCES || gh variable set MIN_INSTANCES --body 0
direct="$(env_value NEON_DATABASE_URL_DIRECT)"
if [ -n "$direct" ]; then printf %s "$direct" | gh secret set DATABASE_URL_DIRECT; fi

cat <<EOF

Done. Deploy now with:  gh workflow run ci-cd.yml -f reload_corpus=true
(every green push to main deploys after this). MIN_INSTANCES=0 stays inside Cloud Run's Always Free tier;
set it to 1 during a review window for no cold starts (paid from the trial credit):  gh variable set MIN_INSTANCES --body 1
EOF
