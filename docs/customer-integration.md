# Customer Application Integration Contract

This platform is language-independent. Your AI application may be written in Python, Node.js, Java, Go, or any other stack as long as it ships as a Docker image and implements this HTTP contract.

---

## 1. Required HTTP Endpoints

### `GET /health`
Returns HTTP `200` when the service is ready to accept prediction traffic.
```json
{
  "status": "healthy"
}
```

### `GET /model-info`
Returns metadata about the deployed model and prompt configuration.
```json
{
  "model": "gpt-4o-mini",
  "prompt_version": "v2"
}
```

### `POST /predict`
Receives a test case from the golden dataset and returns the generated answer.

**Request:**
```json
{
  "question": "How do I reset my password?",
  "request_id": "test-001",
  "metadata": {
    "test_id": "test-001"
  }
}
```

**Response (HTTP `200`):**
```json
{
  "answer": "Use the password reset option.",
  "model": "example-model",
  "prompt_version": "v2",
  "metadata": {
    "test_id": "test-001"
  },
  "token_usage": {
    "prompt_tokens": 120,
    "completion_tokens": 35
  }
}
```

Notes:
- `answer` must be a non-empty string.
- `metadata` must be a JSON object (echoing `test_id` is recommended).
- `model`, `prompt_version`, and `token_usage` are optional at the top level (or inside `metadata`).
- Endpoint paths (`/health`, `/predict`, `/model-info`), container port (default `8000`), and timeouts are configurable per registered application.

---

## 2. Container Requirements

- Expose a single HTTP port (default `8000`).
- Prefer running as a **non-root user**.
- Ensure the root filesystem can be mounted **read-only** (write temporary files only under `/tmp`).
- Do **not** embed registry credentials or production admin secrets in the Dockerfile or image layers.
- Publish images to GHCR, Docker Hub, or AWS ECR and submit the **immutable digest** (`sha256:<64 hex chars>`).

---

## 3. Onboarding Steps

1. Register or sign in on the platform dashboard (or `POST /api/v1/auth/register`).
2. Create a project (`POST /api/v1/projects`).
3. If your image is private, store a read-only registry token (`POST /api/v1/registry-credentials`).
4. Upload a golden dataset (`POST /api/v1/projects/{project_id}/datasets`).
5. Register your external application (`POST /api/v1/projects/{project_id}/applications`).
6. Generate a CI/CD API key (`POST /api/v1/auth/api-keys`) and store it in your repo's secrets as `MRDS_API_KEY`.
7. Add `docs/customer-github-actions.yml` to your application repository.

---

## 4. Verifying Signed Webhook Callbacks

When a callback webhook URL and secret are configured on your project, every callback includes:
- `X-MRDS-Event`: e.g. `evaluation.completed`, `evaluation.failed`, `evaluation.cancelled`
- `X-MRDS-Timestamp`: Unix epoch seconds string
- `X-MRDS-Signature`: `sha256=<hex HMAC-SHA256(secret, "<timestamp>.<raw_body>")>`

Always verify the signature using constant-time comparison before trusting the payload.
