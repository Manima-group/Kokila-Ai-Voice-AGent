"""One Sarvam chat completion, to check SARVAM_API_KEY works. The key is read from the environment, never printed.

Run (from the repo root, on a machine that can reach api.sarvam.ai):
    docker run --rm --env-file .env -v "$PWD/backend/scripts:/s:ro" python:3.12-slim \
        sh -c "pip install -q sarvamai && python /s/sarvam_hello.py"
"""

import os
import sys

from sarvamai import SarvamAI

MODEL = os.environ.get("SARVAM_MODEL", "sarvam-105b-conversations")  # Sarvam's model for real-time dialogue and voice agents


def main() -> int:
    key = os.environ.get("SARVAM_API_KEY", "")
    if not key:
        print("SARVAM_API_KEY is not set (add it to .env)", file=sys.stderr)
        return 1
    client = SarvamAI(api_subscription_key=key)
    complete = getattr(client.chat, "completions_v2", None) or client.chat.completions  # v2 in newer SDKs
    response = complete(
        model=MODEL,
        messages=[{"role": "user", "content": "Say hello in Telugu and Hindi, one short line each."}],
        max_tokens=400,
    )
    print(f"model: {MODEL}")
    print(response.choices[0].message.content)
    return 0


if __name__ == "__main__":
    sys.exit(main())
