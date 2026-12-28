# Customer Onboarding Guide

Your AI application remains completely independent of MRDS. It can be written in Python, Node.js, Java, Go, or any language packaged as a Docker image.

## 1. Implement the HTTP Contract

Expose:
- `GET /health` → `{"status": "healthy"}`
- `GET /model-info` → `{"model": "your-model", "prompt_version": "v1"}`
- `POST /predict`
  - Request: `{"question": "...", "request_id": "TC001", "metadata": {"test_id": "TC001"}}`
  - Response: `{"answer": "...", "model": "...", "prompt_version": "v1", "metadata": {"test_id": "TC001"}, "token_usage": {"prompt_tokens": 100, "completion_tokens": 25}}` (`token_usage` optional)

Run as a non-root user and keep the root filesystem read-only compatible (write temp files only to `/tmp`).

## 2. Onboard in MRDS Dashboard

1. Register or sign in at `[MANUAL_REQUIRED: MRDS_PUBLIC_API_BASE_URL]`.
2. Create a **Project**.
3. Upload a **Golden Dataset** (JSON array with `test_id`, `question`, `expected_answer`, optional `reference_context`, `evaluation_criteria`, `is_safety_critical`).
4. If your image is in a **private** registry, open **Registry Credentials** and store a **read-only** registry token (GHCR/Docker Hub). This is encrypted at rest and is **separate** from your MRDS API key.
5. Register your **Application** (registry type, repository, endpoints, port, dataset, optional credential).
6. Configure **Release Policy** thresholds and optional **Slack** incoming webhook.
7. Open **CI/CD Integration**, generate an API key (`mrds_live_...`), and copy it immediately (shown only once).

## 3. Configure Customer GitHub Repository

Go to: **GitHub Repository → Settings → Secrets and variables → Actions**

- **Secret:** `MRDS_API_KEY` = your `mrds_live_...` key (authenticates with MRDS only).
- **Variables:**
  - `MRDS_API_URL` = `[MANUAL_REQUIRED: MRDS_PUBLIC_API_BASE_URL]`
  - `MRDS_PROJECT_ID` = `proj-...`
  - `MRDS_APP_ID` = `app-...`
  - `MRDS_DATASET_ID` = `ds-...`

Copy [examples/customer-integration/.github/workflows/mrds-evaluation.yml](../examples/customer-integration/.github/workflows/mrds-evaluation.yml) into your repo at `.github/workflows/mrds-evaluation.yml`.

## 4. Key Rotation

If an `MRDS_API_KEY` is compromised or due for rotation, click **Rotate** in the Dashboard (or call `POST /api/v1/auth/api-keys/{key_id}/rotate`). The old key is revoked immediately and a replacement `mrds_live_...` key is returned once. Update the `MRDS_API_KEY` secret in GitHub Actions.
