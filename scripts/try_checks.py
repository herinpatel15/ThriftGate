"""Send one task of each type through the running gateway and show the check results.

This is a quick demo, not a measurement. Five answers say nothing about a pass rate.
"""

import os
import sys

import httpx

URL = "http://127.0.0.1:8000/v1/chat/completions"

NOTICE = (
    "The library opens at nine on weekdays. On Saturdays it opens at eleven. "
    "Members may borrow six books for three weeks. Late books cost ten cents per day."
)

EXAMPLES = [
    (
        "json: city and country",
        "Give me a JSON object with the keys city and country for Paris. Only JSON, no ``` marks.",
        {
            "type": "json",
            "json_schema": {
                "type": "object",
                "properties": {"city": {"type": "string"}, "country": {"type": "string"}},
                "required": ["city", "country"],
            },
        },
    ),
    (
        "json: asked for a table instead (should fail)",
        "Write a small Markdown table with two cities and their countries. No JSON.",
        {"type": "json"},
    ),
    (
        "quote: how many books",
        f"Text: {NOTICE}\n\nHow many books may members borrow? "
        "Reply with one sentence copied exactly from the text and nothing else.",
        {"type": "quote", "source": NOTICE},
    ),
    (
        "code: is_even",
        "Write a Python function is_even(n) that returns True for even whole numbers. Only code.",
        {"type": "code", "tests": "assert is_even(4) is True\nassert is_even(7) is False"},
    ),
    (
        "code: roman numerals",
        "Write a Python function to_roman(n) that turns 1 to 3999 into a Roman numeral. Only code.",
        {
            "type": "code",
            "tests": "assert to_roman(4) == 'IV'\nassert to_roman(1994) == 'MCMXCIV'",
        },
    ),
]


def main() -> int:
    key = os.environ.get("THRIFTGATE_KEY")
    if not key:
        print("Set THRIFTGATE_KEY first. The README shows how to create a key.")
        return 1
    headers = {"Authorization": f"Bearer {key}"}
    for title, prompt, task in EXAMPLES:
        body = {
            "model": "local",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "task": task,
        }
        print(f"\n{title}")
        try:
            response = httpx.post(URL, json=body, headers=headers, timeout=180)
        except httpx.RequestError:
            print("  Cannot reach the gateway. Is it running on port 8000?")
            return 1
        data = response.json()
        if response.status_code != 200:
            print(f"  ERROR {response.status_code}: {data.get('error', data)}")
            continue
        info = data["thriftgate"]
        check = info["check"]
        print(f"  {'PASS' if check['passed'] else 'FAIL'}: {check['reason']}")
        print(f"  model {info['attempts'][-1]['latency_ms']} ms, check {check['duration_ms']} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
