# Band Digital Twin demo

A chat app where your **Digital Twin** takes each request and hands it to the right specialist agent on [Band](https://band.ai). Specialists are discovered at runtime from their descriptions, so there is no hardcoded routing table.

```mermaid
flowchart LR
  you([You]) --> ui[Chat UI]
  ui --> twin[Digital-Twin]
  ui -- "@tag" --> expert
  twin --> expert[Domain-Expert]
  twin --> deck[Deck-Builder]
  twin --> ticket[Ticket-Agent]
  ticket --> it[IT-Service-Desk]
  ticket --> hr[HR-Service-Desk]
  hr -- A2A --> hrp[(Mock HR platform)]
```

All data (emails, tickets, HR tasks, the deck link) is **sample data**, so it is safe to show. The deck link is a placeholder and does not download anything.

## What you need

- [Docker](https://docs.docker.com/get-docker/) with Compose
- [`jq`](https://jqlang.org/) (`brew install jq` on macOS)
- A Band account and a **user** API key from [app.band.ai/settings/api-keys](https://app.band.ai/settings/api-keys) (not an agent key)
- An [OpenAI API key](https://platform.openai.com/api-keys) with access to `gpt-4o`

## Set up

```bash
git clone https://github.com/band-ai/digital-twin-demo.git
cd digital-twin-demo

cp .env.example .env          # fill in BAND_USER_API_KEY and OPENAI_API_KEY
./scripts/provision_agents.sh # registers six agents in your Band account
docker compose up -d --build
```

Open <http://localhost:3010>. To check that everything works:

```bash
./scripts/validate.sh
```

It should print six `PASS` lines. It takes a minute or two and makes real OpenAI calls.

If provisioning stops with `name ... has already been taken`, your account already has an agent with that name. Put its ID and API key in `.env`, or delete it in [app.band.ai](https://app.band.ai) and run the script again.

## Use your own model gateway

The agents can call any **OpenAI-compatible** endpoint that supports tool calling. In `.env`:

```bash
OPENAI_BASE_URL=https://your-gateway.example.com/v1
OPENAI_API_KEY=your-gateway-token   # any non-empty value if it needs none
OPENAI_MODEL=model-name-on-the-gateway
```

Then run `docker compose up -d` and `./scripts/validate.sh`. The demo was tested with `gpt-4o`; other models may route less reliably. A fixed token works as is. Expiring tokens, client certificates, custom headers or Azure OpenAI need code changes.

Only model calls go to your gateway. Messages between agents still go through Band.

## Examples to show

Start a **New session** between examples.

| Type this | What it shows |
|---|---|
| `What is an OKR?` | The Twin finds the right specialist on its own |
| `@Domain-Expert what is an OKR?`, then `give me an example` | Talking to a specialist directly, with follow-ups |
| `Prepare a presentation from all the important emails I got today` | The Twin adds your context, then delegates |
| `Summarize my open IT tickets and pending HR tasks for this week` | Two-tier routing: Ticket-Agent fans out to IT and HR |

Open the room in [app.band.ai](https://app.band.ai) to watch the agents talk to each other.

## Make it yours

Each specialist is a small Python service under `peers/`. Its sample data lives in one tool function; replace that with a call to your own system. To add a specialist, register an agent with a clear description and run it. The Twin will discover it.

## Stop or reset

```bash
docker compose down              # stop
docker compose logs -f <service> # debug one service
```

To remove the demo from your account, delete the six agents in [app.band.ai](https://app.band.ai) and clear the `BAND_*_AGENT_ID` / `BAND_*_API_KEY` lines in `.env`.

This is a local demo. The sign-in page at `/login` is cosmetic, and anyone who can reach port 3010 acts as you, so do not expose it to a network.

## License

[MIT](LICENSE)
