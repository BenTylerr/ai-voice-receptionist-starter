# AI Voice Receptionist Starter

A small FastAPI service that sits behind a Bland AI voice receptionist. When a call ends, Bland posts the transcript to this service. The service works out what the caller wanted, scores the lead, and routes it to a CRM sync, a booking request, or a person.

It is a starter, not a finished product. The CRM, calendar and notification calls are stubs that log what they would send, so you can run everything locally without accounts or keys.

## What it does

- Accepts Bland end of call webhooks at `POST /webhooks/bland`
- Checks an HMAC SHA256 signature when `BLAND_WEBHOOK_SECRET` is set
- Reads only what the caller said, so the agent's own questions do not skew intent
- Pulls name, phone and email from the fields the agent collected, with the transcript as a fallback
- Classifies intent: emergency, complaint, reschedule, booking, quote, billing or general
- Scores the lead from 0 to 100 with a written reason for every point
- Routes the call:
  - emergencies and complaints always go to the human escalation queue
  - qualified booking or reschedule calls become booking requests
  - other qualified leads sync to the CRM
  - low scoring calls go to nurture
- Handles webhook retries safely. A repeated `call_id` returns the stored result and does not create a second CRM record or escalation

## Architecture

```mermaid
flowchart LR
    Caller([Caller]) --> Bland[Bland AI voice agent]
    Bland -- end of call webhook --> API[FastAPI /webhooks/bland]
    API --> Sig{Signature valid?}
    Sig -- no --> Reject[401 rejected]
    Sig -- yes --> Dup{call_id seen before?}
    Dup -- yes --> Stored[Return stored result]
    Dup -- no --> Extract[Extract contact, intent, service, urgency]
    Extract --> Score[Score lead 0 to 100]
    Score --> Route{Route}
    Route -- emergency or complaint --> Esc[Human escalation queue]
    Route -- qualified booking --> Book[Booking request]
    Route -- qualified lead --> CRM[CRM sync]
    Route -- low score --> Nurture[Nurture]
    Esc --> Store[(SQLite)]
    Book --> Store
    CRM --> Store
    Nurture --> Store
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app:app --reload
```

Send the sample call:

```bash
curl -X POST http://127.0.0.1:8000/webhooks/bland \
  -H "Content-Type: application/json" \
  --data @sample_webhook.json
```

Then look at the escalation queue:

```bash
curl http://127.0.0.1:8000/escalations
```

## Example response

The sample call is a caller reporting a leaking water heater who wants a repair today. Because it mentions a leak, it is treated as an emergency and sent to a person.

```json
{
  "duplicate": false,
  "call_id": "demo-call-0001",
  "route": "human_escalation",
  "lead": {
    "name": "Dana",
    "intent": "emergency",
    "urgency": "urgent",
    "score": 90,
    "reasons": [
      "intent 'emergency' matched 'leaking'",
      "phone number on file",
      "email captured",
      "name captured",
      "service mentioned: 'repair'",
      "call lasted a minute or more",
      "emergency calls always go to a person"
    ]
  }
}
```

## Tuning

- Intent and urgency keywords live in `INTENT_KEYWORDS`, `SERVICE_KEYWORDS` and `URGENCY_KEYWORDS` at the top of `app.py`. Change the lists to fit the business.
- `QUALIFIED_THRESHOLD` in `.env` sets the score a lead needs to count as qualified.
- To connect a real CRM or calendar, replace the body of `push_to_crm`, `create_booking_request` and `notify_on_call`. Keep the idempotency key so retries stay safe.

## Tests

```bash
pytest -q
```

The tests cover routing for each intent, retries, signature checks, bad payloads, and making sure the agent's speech does not drive intent.

## Notes on going to production

- Move processed calls from SQLite to Postgres if more than one instance runs.
- Put the service behind HTTPS and always set the webhook secret.
- Keep a person in the loop for anything urgent. The router flags those calls, it does not decide how to handle them.

## License

MIT
