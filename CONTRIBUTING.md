# Contributing to ThriftGate

Bug reports, ideas and pull requests are welcome.

## Before you open a pull request

1. Open an issue first for a large change, so that we can agree on the idea.
2. Start Docker, then run `docker compose up -d --wait`.
3. Run these. All must pass:

   ```sh
   uv run ruff check .
   uv run ruff format --check .
   uv run pytest
   ```

4. Add a test for every new behaviour. Use fake models, so that tests cost nothing.

## Rules that keep users safe

- A private request must never reach a hosted model.
- Never store or print prompt text, answer text or API keys.
- A paid call must be counted against the budget, also when something breaks.
- Model code only runs inside the locked-down container.

## Reporting a security problem

Do not put the details in a public issue. Use "Report a vulnerability" on the Security tab of
the GitHub repository, if it is turned on. If not, open an issue that asks for a private contact.

## Good first ideas

- A new check type, for example a number rule such as "total equals price times count".
- Streaming responses.
- Test ThriftGate on Windows.
