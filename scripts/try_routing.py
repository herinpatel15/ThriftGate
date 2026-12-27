"""Show the routing rules on the running gateway: stay local, move up, or stay private.

The "bad answer" examples ask for a table and then check for JSON, so that the small
model fails on purpose. With the simulated hosted model the second try fails too,
because its answer is a fixed sentence and not JSON.
"""

import os
import sys

import httpx

URL = "http://127.0.0.1:8000/v1/chat/completions"

GOOD = "Give me a JSON object with the keys city and country for Paris. Only JSON, no ``` marks."
BAD = "Write a Markdown table with two cities and their countries. No JSON."

EXAMPLES = [
    ("1. Good answer: stays local", {"model": "auto"}, GOOD),
    ("2. Bad answer: moves up to the hosted model", {"model": "auto"}, BAD),
    ("3. Bad answer, but private: stays local", {"model": "auto", "private": True}, BAD),
    ("4. Private, sent to hosted: refused", {"model": "hosted", "private": True}, GOOD),
]


def main() -> int:
    key = os.environ.get("THRIFTGATE_KEY")
    if not key:
        print("Set THRIFTGATE_KEY first. The README shows how to create a key.")
        return 1
    headers = {"Authorization": f"Bearer {key}"}
    for title, options, prompt in EXAMPLES:
        body = {
            **options,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "task": {"type": "json"},
        }
        print(f"\n{title}")
        try:
            response = httpx.post(URL, json=body, headers=headers, timeout=300)
        except httpx.RequestError:
            print("  Cannot reach the gateway. Is it running on port 8000?")
            return 1
        data = response.json()
        if response.status_code != 200:
            print(f"  STOPPED {response.status_code}: {data['error']['message']}")
            continue
        info = data["thriftgate"]
        for number, attempt in enumerate(info["attempts"], start=1):
            result = "PASS" if attempt["check"]["passed"] else "FAIL"
            cost = attempt["cost_usd"]
            print(
                f"  try {number}: {attempt['route']} ({attempt['upstream_model']}) {result}, "
                f"{attempt['latency_ms']} ms, cost {'unknown' if cost is None else f'${cost}'}"
            )
        print(f"  moved up: {info['escalated']}, kept private: {info['kept_private']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
