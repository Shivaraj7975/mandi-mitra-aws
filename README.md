# 🌾 Mandi Mitra: Where should I sell my crop today?

**Team Pied Pipers** · Campus to Cloud Hackathon, Techfest IIT Bombay × AWS

| Member | Role |
|---|---|
| Shivaraj Shegunasi | Team leader |
| Pushkar Tiwari | Member |
| Goureesh Doddamani | Member |
| Saish Kelvekar | Member |

🔗 **Live app:** [App URL]  ·  ☁️ Built on the **AWS Free Tier**

---

## The problem
The highest mandi price is not the best price. A farmer near Hubballi can't easily tell whether a mandi 100 km away pays more **after transport cost**, so most farmers sell at the nearest mandi or to a middleman and lose money every season. Government price data (Agmarknet) exists, but it's English-only, has several rows per mandi and ignores transport.

## What Mandi Mitra does
- **Ranks mandis by take-home money:** latest government prices minus estimated transport cost, multiplied by the farmer's quantity.
- **Shows one clear number:** "₹X more than your nearest mandi".
- **Breaks the result down transparently:** mandi price → transport → take-home, plus an interactive map with the route.
- **Gives AI advice in Kannada, Hindi or English** (Amazon Bedrock, Amazon Nova Lite), with a 🔊 read-aloud button.
- **Sends daily price alerts by email:** Amazon EventBridge runs a check at 9 AM IST and Amazon SNS emails the farmer.
- **Shows consistent prices:** one price per mandi (the average across varieties for the latest date), cached for 15 minutes.
- **Never breaks:** labelled fallback data if the government API is down, and rule-based advice if Bedrock is unavailable.

## Architecture
```
Browser ──HTTPS──> Amazon API Gateway (HTTP API) ──> AWS Lambda (Python 3.12)
                                                        ├─> data.gov.in Agmarknet API
                                                        ├─> Amazon Bedrock (Nova Lite)
                                                        ├─> Amazon DynamoDB (alerts)
                                                        └─> Amazon SNS (alert emails)
Amazon EventBridge (daily 9 AM IST) ──────────────────> AWS Lambda (check alerts)
```

| AWS service | Purpose |
|---|---|
| AWS Lambda | Web app, price ranking, AI advice, alerts |
| Amazon API Gateway | Public HTTPS endpoint |
| Amazon Bedrock | Advice in the farmer's language |
| Amazon DynamoDB | Stores price alerts |
| Amazon SNS | Alert emails with per-alert filter policies |
| Amazon EventBridge | Daily scheduled alert check |
| AWS IAM / CloudWatch | Least-privilege role, logs |
| AWS SAM / CloudFormation | Infrastructure as code, one-command deploy |

## Project structure
```
mandi-mitra/
├── src/
│   ├── app.py        # Lambda: routes, price ranking, Bedrock advice, alerts
│   └── index.html    # Trilingual web app (English / ಕನ್ನಡ / हिंदी) with map
├── template.yaml     # AWS SAM template (all AWS resources)
├── deploy.sh         # One-command deploy (AWS CloudShell)
└── run_local.py      # Run locally without AWS
```

## API
| Method | Path | Description |
|---|---|---|
| GET | `/` | Web app |
| GET | `/api/prices?commodity=Onion&state=Karnataka&district=Dharwad&qty=20&rate=1.5` | Mandis ranked by take-home money |
| POST | `/api/advise` | AI advice (`lang`: `en`, `kn` or `hi`) |
| POST | `/api/subscribe` | Create a price alert |
| POST | `/api/check` | Run the alert check now (demo) |

## Deploy (AWS CloudShell, about 5 minutes)
1. Sign in to the AWS Console and open **CloudShell**.
2. Click **Actions → Upload file** and upload the project zip. Then run:
   ```bash
   unzip -o mandi-mitra.zip && cd mandi-mitra && bash deploy.sh
   ```
3. The script prints the **app URL** when it finishes.

The stack deploys to `ap-southeast-2` (Sydney), the region enabled for our account. To use your own data.gov.in API key, run:
```bash
DATA_GOV_API_KEY=your_key bash deploy.sh
```

**Bedrock:** if the advice card shows "Smart rules", open the Amazon Bedrock console and enable access to **Amazon Nova Lite**.

## Run locally (no AWS needed)
```bash
python run_local.py
# open http://localhost:8000
```
Alerts are stored in memory and the alert "emails" are printed in the terminal.

## Clean up
```bash
sam delete --stack-name mandi-mitra --region ap-southeast-2
```
⚠️ Keep the app running until Demo Day (17 December 2026).

## Data and credits
- Mandi prices: Government of India, Agmarknet ([data.gov.in](https://data.gov.in)), "Current Daily Price of Various Commodities from Various Markets (Mandi)"
- Map: Leaflet and © OpenStreetMap contributors
- Distances are estimates (straight-line distance × 1.3 road factor)
