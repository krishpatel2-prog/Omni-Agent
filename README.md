# Omni-Agent — Autonomous Goal-Oriented AI Assistant

An autonomous, stateful AI agent that turns natural-language, voice, or image-assisted instructions into multi-step execution plans, orchestrates real-world tools, pauses for human-in-the-loop (HITL) clarification or approval, self-corrects on failures, and retains long-term user memory across sessions.

---

## 🎥 Demo

https://github.com/user-attachments/assets/b91e8a21-37d0-40c9-bf19-db40250807a6

---

## ✨ Key Features

- **Autonomous LangGraph State Machine:** Decomposes goals into dependency-aware steps (`parse_input` → `load_memory` → `plan_task` → `execute_step` ↔ `evaluate_progress` / `replan` / `wait_for_human` → `summarize` → `save_memory`).
- **Smart Human-in-the-Loop (HITL):**
  - Asks free-text clarifying questions only when critical details are missing, then replans around your answers.
  - Pauses before sensitive actions (like `send_email` or `google_calendar`) with interactive approval previews.
- **Live Execution Graph & SSE Streaming:** Streams real-time step progress over Server-Sent Events (with keep-alive heartbeats for proxy stability) into a resizable split-pane Chat + interactive `@xyflow/react` DAG view.
- **Self-Serve Google Workspace Integration:** Connect any Google account directly from the **Agents** tab via OAuth2 so the agent sends emails (`Gmail`) and schedules events (`Google Calendar`) using that account—no manual token copying required.
- **Neural Storage (Cross-Session Memory):** Automatically extracts durable user preferences, facts, and email contacts into Supabase (`user_preferences` and `memory_facts`) and recalls them in future sessions.
- **Rich Tool Ecosystem:** Web search (Tavily / DuckDuckGo), verified inline place/food image search (`image_search`), web scraping, local business search, OpenStreetMap geocoding, weather, news, SerpApi flights/hotels, Google Calendar, Gmail, and voice transcription (Groq Whisper `whisper-large-v3-turbo`).
- **6-Tier Free LLM Router:** LiteLLM `Router` with automatic failover across Groq, Google Gemini (`gemini-2.5-flash` for high-capacity synthesis & vision), Cerebras, GitHub Models, OpenRouter, and optional local Ollama.
- **Durable Execution:** Temporal.io workflow (`AgentExecutionWorkflow`) and background worker support for crash-proof long-running tasks and signal-based HITL pauses.

---

## 🏗️ Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                Frontend: Next.js 15 + React 19                  │
│   Chat UI  │  @xyflow/react Live Graph  │  Agents  │  Storage   │
└──────────────────────────────┬──────────────────────────────────┘
                               │ REST + Server-Sent Events (SSE)
┌──────────────────────────────▼──────────────────────────────────┐
│               Backend API: FastAPI (Python 3.12)                │
│   Auth / Rate-Limit Middleware  │  SSE Keepalive  │  OAuth/STT  │
└──────────────┬───────────────────────────────────┬──────────────┘
               │ Direct Graph Stream (/api/chat)   │ Durable Jobs
               │                                   ▼
               │                   ┌──────────────────────────────┐
               │                   │    Temporal.io Engine        │
               │                   │ (AgentExecutionWorkflow)     │
               │                   └──────────────┬───────────────┘
               ▼                                  ▼
┌─────────────────────────────────────────────────────────────────┐
│             Agent Core: LangGraph State Machine                 │
│  parse_input → load_memory → plan_task → execute_step ↔ eval    │
└──────────────┬───────────────────────────────────┬──────────────┘
               │                                   │
┌──────────────▼──────────────┐     ┌──────────────▼──────────────┐
│  LiteLLM Router (6-Tier)    │     │  13 Registered Tools        │
│  Groq · Gemini · Cerebras   │     │  Search · Images · Weather  │
│  GitHub · OpenRouter · Local│     │  Maps · Gmail · Calendar    │
└─────────────────────────────┘     └─────────────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────────────┐
│        Data & Infra: Supabase (PostgreSQL + pgvector),          │
│        Redis 7, Mem0, Langfuse                                  │
└─────────────────────────────────────────────────────────────────┘
```

---

## 📁 Project Structure

```text
omni-agent/
├── apps/
│   ├── web/                        # Next.js 15 Frontend (React 19, Tailwind, Zustand, @xyflow/react)
│   │   └── src/
│   │       ├── app/                # App Router pages (Landing & Dashboard)
│   │       ├── components/         # Chat, Execution Graph, AgentsPanel, MemoryManager
│   │       └── stores/             # Zustand execution & UI stores
│   └── api/                        # FastAPI Backend + LangGraph Agent Core (Python 3.12)
│       ├── src/
│       │   ├── agent/              # graph.py, state.py, prompts.py, llm_router.py, tools/
│       │   ├── api/                # chat.py, integrations.py, memory.py, executions.py, voice.py
│       │   ├── models/             # SQLAlchemy models
│       │   ├── services/           # gmail_service.py, execution_service.py, streaming_service.py
│       │   └── workflows/          # Temporal AgentExecutionWorkflow & worker
│       └── tests/                  # Pytest unit & API test suite
├── infra/                          # Temporal dynamic config
└── docker-compose.yml              # Local PostgreSQL (pgvector), Redis, Temporal Server + UI
```

---

## 🚀 Quick Start (Local Development)

### Prerequisites
- **Node.js 20+**
- **Python 3.12+** and [uv](https://docs.astral.sh/uv/)
- **Docker & Docker Compose** (optional if using hosted Supabase/Redis)

### 1. Clone & Install

```bash
git clone https://github.com/krishpatel2-prog/Omni-Agent.git
cd Omni-Agent

# Frontend
cd apps/web
npm install

# Backend
cd ../api
uv sync
```

### 2. Configure Environment Variables

Create `apps/api/.env` (and/or root `.env`) with your keys:
- **LLMs:** `GROQ_API_KEY`, `GEMINI_API_KEY` *(recommended for high-capacity summarization & vision)*, plus optional `CEREBRAS_API_KEY`, `GITHUB_TOKEN`, `OPENROUTER_API_KEY`
- **Database:** `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`
- **Tools & OAuth:** `TAVILY_API_KEY`, `SERPAPI_API_KEY`, `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `FRONTEND_URL=http://localhost:3000`
- **Frontend (`apps/web/.env.local`):** `NEXT_PUBLIC_API_URL=http://127.0.0.1:8000`

### 3. Start Local Infrastructure (Optional)

```bash
docker-compose up -d  # Starts pgvector Postgres (:5432), Redis (:6379), Temporal (:7233), Temporal UI (:8080)
```

### 4. Run Development Servers

```bash
# Terminal 1 — FastAPI Backend
cd apps/api
uv run uvicorn src.main:app --reload --port 8000

# Terminal 2 — Temporal Worker (optional, for durable workflows)
cd apps/api
uv run python -m src.workflows.worker

# Terminal 3 — Next.js Frontend
cd apps/web
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) (Dashboard: [http://localhost:3000/dashboard](http://localhost:3000/dashboard), API Docs: [http://localhost:8000/docs](http://localhost:8000/docs)).

---

## 🧪 Running Tests

```bash
# Backend tests
cd apps/api
uv run pytest tests/test_agent_graph.py tests/test_api.py -v

# Frontend tests & type-check
cd apps/web
npx tsc --noEmit
npm test
```

---

## ☁️ Deployment (Render + Vercel + Google OAuth)

1. **Backend (Render):** Deploy `apps/api` and set `FRONTEND_URL` to your Vercel URL (no trailing slash), along with your Supabase, LLM, and Google OAuth (`GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`) environment variables.
2. **Frontend (Vercel):** Deploy `apps/web` and set `NEXT_PUBLIC_API_URL` to your Render backend URL (no trailing slash).
3. **Google Cloud Console:** Add `https://<your-render-backend>.onrender.com/api/integrations/google/callback` (and `http://127.0.0.1:8000/api/integrations/google/callback` for local dev) under **Authorized redirect URIs**. Users can then connect their Google account directly in the **Agents** tab.

---

## 📜 License

MIT
