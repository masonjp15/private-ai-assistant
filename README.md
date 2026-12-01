# Private AI Assistant

A self-hosted AI assistant that answers members' questions from an organization's own documents. Everything runs on one laptop: the language model, the vector database, the file storage, the chat interface and the monitoring. No cloud account, API key or permission from any vendor is needed.

Built for a real "customer," a university fraternity chapter whose members kept getting wrong answers about dues, events and rules from the group chat. Deployed on an M3 MacBook with 8 GB of RAM and tested from an iPhone.

![Member asking a question from a phone](docs/screenshots/phone-chat.png)

## The problem

Before building anything, I surveyed the chapter (9 responses: 4 new members, 5 officers):

| Finding | Result |
| --- | --- |
| Where members look for answers | Group chat (5), asking someone (4), announcements app (4), a document (0) |
| Got a wrong or missing answer recently | 6 of 9 |
| Most common topic | Event dates and times (5 of 9) |
| Officers' most repeated questions | Housing, merch, board applications, house rules |

Nobody reads the documents, so the same questions get answered over and over, often wrong. The goal: one place that answers from the official documents and says "I don't know" when they don't cover something.

## What it does

- Answers questions in plain English using only the organization's documents, and lists its sources
- Declines questions the documents can't answer instead of making something up
- Separates admins (upload documents, approve members) from members (chat only)
- Works on a phone or laptop through a web chat interface
- Exposes an OpenAI-compatible API, so any OpenAI client can use it
- Measures its own accuracy with an evaluation script built from real member questions
- Reports usage and latency metrics to Prometheus and Grafana

## Architecture

```mermaid
flowchart LR
    user["Member<br/>(phone or laptop)"] -->|"HTTP :3000"| webui["Open WebUI<br/>login + roles"]
    admin["Admin"] -->|"upload + ingest"| api
    webui -->|"OpenAI-compatible API"| api["rag-api<br/>FastAPI (Python)"]
    subgraph vm["Colima VM (Docker)"]
        webui
        api
        s3[("SeaweedFS<br/>S3 file storage")]
        qdrant[("Qdrant<br/>vector database")]
        prom["Prometheus"]
        grafana["Grafana"]
    end
    api --> s3
    api --> qdrant
    api -->|"embed + chat"| ollama["Ollama on macOS<br/>phi4-mini + nomic-embed-text"]
    prom -->|"scrape /metrics"| api
    grafana --> prom
```

How a question is answered (retrieval-augmented generation):

1. **Ingest (admin, once per document change).** Documents are stored in SeaweedFS, split into 250-word chunks with 50-word overlap, prefixed with their document title, turned into 768-number vectors by `nomic-embed-text`, and saved in Qdrant.
2. **Retrieve.** The question is embedded the same way, and Qdrant returns the 4 closest chunks.
3. **Generate.** `phi4-mini` gets the chunks plus a system prompt that says to answer only from them, and replies with the answer and its source files.

The model runs natively on macOS so it can use the Apple GPU. Everything else runs in containers inside a small Colima VM, which keeps the 8 GB machine usable.

## Self-hosted parts and their cloud equivalents

| Self-hosted (this repo) | Job | Azure equivalent |
| --- | --- | --- |
| Ollama + Phi-4-mini (MIT license) | Chat and embedding models | Azure OpenAI / Azure AI Foundry |
| Qdrant | Vector search | Azure AI Search |
| SeaweedFS (S3-compatible) | Document storage | Azure Blob Storage |
| rag-api (FastAPI) | Ingestion, retrieval, answers | Azure Container Apps |
| Open WebUI | Chat UI, accounts, roles | App Service + Microsoft Entra ID |
| Prometheus + Grafana | Metrics and dashboards | Azure Monitor / Application Insights |

It replaces a paid product like ChatGPT Enterprise or a Copilot Studio agent. Every component is open source, so the whole stack can run with no permission from anyone. Because the API reads all of its settings from environment variables, moving to Azure is mostly a matter of pointing those variables at the managed services.

## Results

I wrote 21 test questions in members' own words: 16 the documents can answer, and 5 they can't (to test that it declines). `eval/run_eval.py` scores each answer on whether it contains the expected facts, and whether the right source document was retrieved.

| Run | Change | Answers correct | Right document retrieved | Avg time |
| --- | --- | --- | --- | --- |
| Baseline | Starting point (temperature 0.2) | 62% | 90% | 4.6 s |
| v2 | Contextual chunk headers | 71% | 90% | 5.4 s |
| v3 | Retrieve 6 chunks instead of 4 | 67% | 90% | 7.5 s |
| v4 | Officer list rewritten as sentences | 62% | 95% | 5.2 s |
| Final A | Repeatable runs (temperature 0, seed 42), no headers | 62% | **100%** | 6.1 s |
| Final B | Repeatable runs, with headers (shipped) | 62% | 95% | **3.2 s** |
| Final B repeat | Same as Final B | 62% | 95% | 3.4 s |

What the numbers actually say:

- **Fixing the data beat tuning the code.** Rewriting the officer list from "Risk Manager: Name" into sentences that match how people ask took retrieval from 90% to 95 to 100%.
- **Measure the noise before trusting a gain.** At temperature 0.2 the same code scored anywhere from 10 to 13 out of 21. Chunk headers looked like a 9-point gain, but with deterministic runs they fixed 3 questions and broke 3. Final B repeated with identical results on every question, so those numbers are trustworthy.
- **More context hurt a small model.** Retrieving 6 chunks instead of 4 made answers worse and 39% slower.
- **The bottleneck is the model, not the search.** It finds the right document 95 to 100% of the time but answers correctly 62% of the time. A larger model would help, but it doesn't fit in 8 GB alongside everything else.

The shipped configuration is Final B: same accuracy as Final A, and about 40% faster.

## Screenshots

| | |
| --- | --- |
| ![API docs](docs/screenshots/api-docs.png) | ![Vectors stored in Qdrant](docs/screenshots/qdrant-chunks.png) |
| Auto-generated API docs | Chunks stored in Qdrant: text, source and a 768-number vector |
| ![Admin user management](docs/screenshots/admin-users.png) | ![Member view](docs/screenshots/member-view.png) |
| Admin approves new members (sign-ups start as "pending") | Members only see the document-grounded assistant |

![Final evaluation runs](docs/screenshots/eval-final.png)

## Quick start

Tested on macOS with Apple Silicon and 8 GB of RAM.

**1. Install the tools and models**

```bash
brew install colima docker docker-compose git
mkdir -p ~/.docker/cli-plugins
ln -sfn "$(brew --prefix)/opt/docker-compose/bin/docker-compose" ~/.docker/cli-plugins/docker-compose
```

Install [Ollama](https://ollama.com/download), then:

```bash
ollama pull phi4-mini
ollama pull nomic-embed-text
launchctl setenv OLLAMA_HOST "0.0.0.0"   # let containers reach Ollama; then quit and reopen Ollama
colima start --cpu 2 --memory 3 --disk 30
```

**2. Configure and start**

```bash
git clone https://github.com/masonjp15/private-ai-assistant.git
cd private-ai-assistant
scripts/setup-secrets.sh          # creates .env and the S3 config with random secrets
docker compose up -d --build
scripts/load-docs.sh              # loads sample-docs/ and builds the index
```

Open http://localhost:3000 and create an account. The first account becomes the admin. Pick `chapter-assistant` from the model list and ask "What time do chapter meetings start?"

To use your own documents: `scripts/load-docs.sh /path/to/folder` (`.md`, `.txt` and `.pdf`).

**3. Run the evaluation**

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install httpx
cp eval/questions.sample.csv eval/questions.csv   # then add your own questions
set -a; source .env; set +a
python eval/run_eval.py --key "$API_KEY" --label baseline
```

Results, including every answer, go to `eval/results-baseline.md`.

**Troubleshooting:** if the API can't reach Ollama, test with `docker run --rm curlimages/curl -s http://host.docker.internal:11434`. If that fails, set `OLLAMA_URL` in `.env` to `http://host.lima.internal:11434`. After any rebuild, wait for `curl localhost:8000/health` before sending requests, then run `scripts/load-docs.sh` again.

## Configuration

Set these in `.env`, then run `docker compose up -d rag-api`. No rebuild needed.

| Variable | Default | What it does |
| --- | --- | --- |
| `CHAT_MODEL` | `phi4-mini` | Ollama model that writes answers |
| `EMBED_MODEL` | `nomic-embed-text` | Ollama model that creates vectors |
| `CHUNK_WORDS` / `OVERLAP_WORDS` | `250` / `50` | Chunk size and overlap (re-ingest after changing) |
| `CHUNK_HEADERS` | `true` | Prefix each chunk with its document title (re-ingest after changing) |
| `TOP_K` | `4` | Chunks retrieved per question |
| `TEMPERATURE` / `SEED` | `0` / `42` | Randomness; 0 makes answers repeatable |

## API

| Method | Path | Auth | Purpose |
| --- | --- | --- | --- |
| `POST` | `/admin/upload` | `x-admin-key` | Store a document in S3 storage |
| `POST` | `/admin/ingest` | `x-admin-key` | Rebuild the vector index from all stored documents |
| `POST` | `/ask` | `Bearer` API key | Ask a question; returns the answer and sources |
| `GET` | `/v1/models` | `Bearer` API key | OpenAI-compatible model list (used by Open WebUI) |
| `POST` | `/v1/chat/completions` | `Bearer` API key | OpenAI-compatible chat (used by Open WebUI) |
| `GET` | `/health`, `/metrics` | none | Readiness check and Prometheus metrics |

## Security and privacy decisions

- **Only the chat UI is reachable from other devices.** Every other service is bound to `127.0.0.1`.
- **Secrets are random and never committed.** `scripts/setup-secrets.sh` generates them; `.env` and the S3 config are gitignored.
- **Least privilege.** New accounts start as "pending" until an admin approves them. Members only see the assistant that answers from documents, not the raw model. Uploading and re-indexing need a separate admin key.
- **The API container runs as a non-root user.**
- **The real documents never leave the laptop.** This repo ships only a made-up sample FAQ. Before indexing, I removed individual members' balances and off-topic content from the source documents.
- **Known gaps:** traffic is plain HTTP (no TLS), and the "pending approval" page shows the admin's contact email by default. Both are listed under next steps.

## Lessons learned

- **Customer discovery shaped the test set.** The questions came from members' own wording, and the survey showed the biggest need (a current events calendar) isn't in any document yet.
- **Data preparation was half the work.** I found two near-identical handbooks that disagreed on a date, a stale handbook, spreadsheets that needed converting to text, and personal data that had to come out.
- **Self-hosting makes you the IT department.** Things that broke along the way:
  - Homebrew wasn't installed.
  - The Ollama app defaults to a paid cloud model.
  - MinIO stopped publishing images, so I switched to SeaweedFS.
  - An eval crashed because it hit a container mid-restart (fix: wait for the health check).
  - Apartment Wi-Fi blocks devices from reaching each other (fix: phone hotspot).
  - Safari refuses plain HTTP unless you type `http://`.
- **Permissionless has a cost.** It's private and free to run, but only works while the laptop is awake and on the same network, and the model that fits on it is small.

## Next steps

- [ ] Add a weekly-updated events calendar document (the top member need)
- [ ] Hybrid search (keyword + vector) so exact names and roles always match
- [ ] Only list sources the answer actually used
- [ ] Add TLS with a Caddy reverse proxy, and set a non-personal admin contact email
- [ ] Remote access with a self-hosted Headscale coordination server
- [ ] Larger model on an always-on host (for example a mini PC with 16 to 32 GB of RAM)
- [ ] Terraform for an Azure version of the same stack

## Repository layout

```
api/               FastAPI service (ingest, retrieve, answer, OpenAI-compatible API)
eval/              Evaluation script and sample questions
infra/             Prometheus and SeaweedFS config
sample-docs/       Made-up sample FAQ to try the system
scripts/           setup-secrets.sh, load-docs.sh
docs/screenshots/  Screenshots used in this README
docker-compose.yml The whole stack
```

## License

MIT. See [LICENSE](LICENSE).
