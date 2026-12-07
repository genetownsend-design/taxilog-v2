# AI Integration & Model Documentation

TaxiLog v2 supports multiple AI providers configurable via the Admin Dashboard (`/admin`).

## Active Providers

- **Disabled**: All AI endpoints return configured/disabled status.
- **Anthropic Claude**: Uses Claude models via the Anthropic API.
- **Google AI (Gemini)**: Uses Gemini models via the `google-genai` SDK.

## Gemini Models

| Feature | Model | Rationale |
|---|---|---|
| **Quick Entry Parsing** (`/api/parse-pickup`) | `gemini-3.5-flash-lite` | Ultra-fast latency and cost-efficient structured extraction from driver shorthand. |
| **Ask About Your Data** (`/api/ask`) | `gemini-3.8-flash` | High-reasoning and accurate query analysis over ledger and shift history. |
| **Shift Debrief** (`/api/debrief`) | `gemini-3.8-flash` | Concise shift and periodic performance breakdown with verified math. |

## Claude Models

| Feature | Model |
|---|---|
| **Quick Entry Parsing** (`/api/parse-pickup`) | `claude-opus-5` |
| **Ask About Your Data** (`/api/ask`) | `claude-sonnet-4-6` |
| **Shift Debrief** (`/api/debrief`) | `claude-sonnet-4-6` |

## Security & Storage

- API keys pasted into the Admin Dashboard are encrypted at rest with Fernet.
- Encryption keys are derived from `SECRET_KEY` or `AI_FERNET_KEY`.
- Configuration is stored in `ai_settings.json` (or GCS blob `ai_settings.json` if configured).
- `ai_settings.json` is strictly excluded from all account and fleet backup ZIP exports and restores.
