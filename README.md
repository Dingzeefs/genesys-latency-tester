# Genesys Webhook Latency Test Server

Test server voor het meten van Genesys trigger- en recording-latency.
Onderdeel van het Gazelle Automated Call Logging project.

## Live URL

```
https://genesys-latency-tester.onrender.com
```

**Webhook endpoint (voor Tijmen / Genesys trigger):**
```
https://genesys-latency-tester.onrender.com/webhook
```

## Wat meet deze server?

| Meting | Beschrijving |
|--------|-------------|
| **Trigger latency** | Tijd tussen het eindigen van het gesprek (Genesys event timestamp) en ontvangst door onze server |
| **Recording latency** | Tijd tussen ontvangst webhook en het moment dat de audio-opname downloadbaar is via de Genesys Recording API |
| **Totale latency** | Som van beide — moet onder de 2 minuten blijven |

## Beslismatrix

| Scenario | Gem. Latency | P90 Latency | Actie |
|----------|-------------|-------------|-------|
| Groen | < 15 sec | < 30 sec | Polling architectuur, direct door |
| Geel | 15-30 sec | 30-60 sec | Ping acceptabel |
| Oranje | 30-60 sec | 60-120 sec | Risico, optimalisaties nodig |
| Rood | > 60 sec | > 120 sec | Streaming architectuur nodig |

## Endpoints

| Endpoint | Method | Beschrijving |
|----------|--------|-------------|
| `/webhook` | POST | Ontvangt Genesys events |
| `/results` | GET | JSON met alle metingen + statistieken |
| `/report` | GET | Markdown rapport (plak-klaar voor Matthe) |
| `/report/html` | GET | HTML rapport met styling |
| `/config` | POST | Stel Genesys bearer token in |
| `/health` | GET | Health check |

## Deployment (Render)

De server draait op Render free tier.

- **Repo:** https://github.com/Dingzeefs/genesys-latency-tester
- **Service:** Web Service, Python 3, free plan
- **Region:** Frankfurt (EU)
- **Build command:** `pip install -r requirements.txt`
- **Start command:** `uvicorn webhook_test:app --host 0.0.0.0 --port $PORT`

### Cold start voorkomen

Render free tier slaapt na 15 min inactiviteit. Cold start duurt ~50 sec.
Als Genesys een webhook stuurt terwijl de server slaapt, gaat het event verloren.

**Oplossing:** Gebruik een gratis ping service om de server wakker te houden.

**cron-job.org:**
1. Ga naar https://cron-job.org en maak een gratis account
2. Maak een nieuwe cron job:
   - **URL:** `https://genesys-latency-tester.onrender.com/health`
   - **Interval:** elke 5 minuten
3. Activeer de job

**Alternatief:** https://uptimerobot.com (gratis, pingt elke 5 min)

Zet de cron job uit wanneer je klaar bent met testen.

## Setup & Gebruik

### 1. Genesys token instellen

Vereist een OAuth Client Credentials token (aan te maken door iemand met Genesys admin-rechten).

Token ophalen:
```bash
curl -X POST "https://login.mypurecloud.de/oauth/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -u "CLIENT_ID:CLIENT_SECRET" \
  -d "grant_type=client_credentials"
```

Token instellen op de server:
```bash
curl -X POST https://genesys-latency-tester.onrender.com/config \
  -H "Content-Type: application/json" \
  -d '{"token": "BEARER_TOKEN_HIER"}'
```

**Let op:** De token wordt in-memory opgeslagen. Na een server restart (cold start) moet je de token opnieuw instellen.

### 2. Webhook URL aan Genesys beheerder geven

Tijmen configureert in Genesys:
- **Event:** `v2.detail.events.conversation.{id}.acw` (After Call Work)
- **Actie:** HTTP POST naar `https://genesys-latency-tester.onrender.com/webhook`
- **Payload:** JSON met minimaal `conversationId` en event timestamp

### 3. Testgesprekken voeren

Minimaal 15 gesprekken:
- 5 kort (< 3 min)
- 5 gemiddeld (3-7 min)
- 5 lang (> 7 min)

Verspreid over ochtend, middag en late middag.

### 4. Resultaten bekijken

- **JSON:** https://genesys-latency-tester.onrender.com/results
- **Markdown rapport:** https://genesys-latency-tester.onrender.com/report
- **HTML rapport:** https://genesys-latency-tester.onrender.com/report/html

## Lokaal draaien

```bash
pip install -r requirements.txt
python webhook_test.py
```

Server draait op `http://localhost:8000`.

## Persistentie

Resultaten worden opgeslagen in `latency_results.json` in dezelfde directory.
Bij een server restart worden eerdere metingen automatisch weer ingeladen.

**Let op bij Render:** het filesystem van free tier is ephemeral. Bij een redeploy zijn de resultaten weg. Download ze tussentijds via `/results`.

## Tech stack

- Python 3.12
- FastAPI
- uvicorn
- httpx (async HTTP client voor Genesys API polling)
