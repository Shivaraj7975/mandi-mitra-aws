#!/bin/bash
# Run this inside AWS CloudShell (Mumbai region, ap-southeast-2).
set -e
cd "$(dirname "$0")"

if ! command -v sam >/dev/null 2>&1; then
  echo "Installing AWS SAM CLI..."
  pip3 install --user aws-sam-cli
  export PATH="$HOME/.local/bin:$PATH"
fi

sam deploy \
  --template-file template.yaml \
  --stack-name mandi-mitra \
  --region ap-southeast-2 \
  --resolve-s3 \
  --capabilities CAPABILITY_IAM \
  --no-confirm-changeset \
  --no-fail-on-empty-changeset \
  ${DATA_GOV_API_KEY:+--parameter-overrides DataGovApiKey=$DATA_GOV_API_KEY}

echo ""
echo "=============================================="
echo " Your app URL:"
aws cloudformation describe-stacks --stack-name mandi-mitra --region ap-southeast-2 \
  --query "Stacks[0].Outputs[?OutputKey=='AppUrl'].OutputValue" --output text
echo "=============================================="
