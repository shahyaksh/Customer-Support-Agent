#!/usr/bin/env bash
# Deploy the brain (chat SSE + the voice WebSocket) to Cloud Run.
#
#   export PROJECT=my-gcp-project ALLOWED_ORIGINS=https://my-app.vercel.app
#   export DATABASE_URL='postgresql://…-pooler…/neondb?sslmode=require' GOOGLE_API_KEY=…
#   export DEEPGRAM_API_KEY=…        # voice (Deepgram Flux speech-to-text + Aura text-to-speech); omit for chat-only
#   export GROQ_API_KEY=…            # optional: adds Groq gpt-oss models to the answer chain
#   ./infra/deploy-gcp.sh
#
# One instance, always on (min = max = 1, ≈$20/month on trial credit): per-session locks, the voice call registry
# (chat replies are also spoken on a live call) and the quota tracker live in process.
set -euo pipefail

: "${PROJECT:?set PROJECT}" "${DATABASE_URL:?set DATABASE_URL}" "${GOOGLE_API_KEY:?set GOOGLE_API_KEY}"
: "${ALLOWED_ORIGINS:?set ALLOWED_ORIGINS}"
REGION="${REGION:-us-east4}"
REPO="${REPO:-support}"
SERVICE="${SERVICE:-support-api}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
REGISTRY="$REGION-docker.pkg.dev/$PROJECT/$REPO"

gcloud config set project "$PROJECT" >/dev/null
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  secretmanager.googleapis.com >/dev/null
gcloud artifacts repositories describe "$REPO" --location "$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION"

RUNTIME_SA="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')-compute@developer.gserviceaccount.com"

# Store every provided secret in Secret Manager; build the --set-secrets list from what exists.
secret_flags() {
  local flags=""
  for var in "$@"; do
    [ -n "${!var:-}" ] || continue
    local name
    name="$(echo "$var" | tr '[:upper:]_' '[:lower:]-')"
    gcloud secrets describe "$name" >/dev/null 2>&1 || gcloud secrets create "$name" --replication-policy=automatic >/dev/null
    printf %s "${!var}" | gcloud secrets versions add "$name" --data-file=- >/dev/null
    gcloud secrets add-iam-policy-binding "$name" --member="serviceAccount:$RUNTIME_SA" \
      --role=roles/secretmanager.secretAccessor >/dev/null
    flags="${flags:+$flags,}$var=$name:latest"
  done
  echo "$flags"
}

echo "▶ brain → Cloud Run"
SECRETS="$(secret_flags GOOGLE_API_KEY GROQ_API_KEY DATABASE_URL DEEPGRAM_API_KEY)"
gcloud builds submit "$ROOT/services/api" --tag "$REGISTRY/api:$TAG"
# ^@^ makes "@" the separator, so a comma-separated ALLOWED_ORIGINS survives. --timeout 3600: SSE turns and voice
# calls are long-lived requests (voice calls end at 10 minutes).
gcloud run deploy "$SERVICE" --image "$REGISTRY/api:$TAG" --region "$REGION" --allow-unauthenticated \
  --cpu 1 --memory 2Gi --min-instances 1 --max-instances 1 --concurrency 50 --timeout 3600 \
  --set-env-vars "^@^ALLOWED_ORIGINS=$ALLOWED_ORIGINS" --set-secrets "$SECRETS"
API_URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "  API: $API_URL"
curl -fsS "$API_URL/healthz" && echo

cat <<EOF

Done. Next:
  1. Ingest the policy corpus into Neon once:
       cd services/api && DATABASE_URL="\$DATABASE_URL_DIRECT" .venv/bin/python -m app.rag.ingest
  2. Vercel: import the repo with root directory apps/web and set NEXT_PUBLIC_API_URL=$API_URL
  3. Add the Vercel URL to ALLOWED_ORIGINS and re-run if it changed (the voice WebSocket checks Origin too).
EOF
