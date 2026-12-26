# Wanger Security (GroupGuard)

The primary application is located in `groupguard-v6/`. Root-level files are retained for compatibility with the current Render service configuration.

## Render deployment

Keep the following settings:

- **Root Directory:** blank (repository root)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `python main.py`
- **Health Check Path:** `/health`

The root `requirements.txt` installs dependencies from `groupguard-v6/requirements.txt`, and the root `main.py` launches the application in `groupguard-v6/`.

Set the required values under Environment Variables:

- `API_ID`
- `API_HASH`
- `TG_SESSION`
- `OWNER_ID`

Additional settings are documented in `.env.example`. Never commit the real `TG_SESSION` or `API_HASH` values to GitHub.

## Repository structure

- `groupguard-v6/`: primary application code, modules, and tests for the latest version
- `main.py`: entry point retained for the current Render configuration
- `requirements.txt`: root dependency file that references the requirements inside `groupguard-v6/`
- `.env.example`: environment-variable template
- `.gitignore`: prevents sensitive and local files from being committed

## Automated security checks

In addition to the Python test suite, GitHub Actions runs two security checks:

- `pip-audit` checks installed requirements for known dependency vulnerabilities.
- `Gitleaks` scans the full Git history for potential keys and tokens. Its output is configured not to disclose suspected secret values.

A failing check turns CI red and must be investigated before merging. These scans do not replace rotating or revoking an exposed secret.

## Run tests

From the repository root:

```bash
python groupguard-v6/run_tests.py
```

Or from the `groupguard-v6` directory:

```bash
python run_tests.py
```

## cron-job.org

To keep the free Render service awake, use:

```
https://YOUR-SERVICE.onrender.com/ping
```

Telegram connection status:

```
https://YOUR-SERVICE.onrender.com/status
```

`/ping` is the dedicated cron-job.org endpoint and returns HTTP 200 with an empty body. Render uses the same empty response from `/health` for its health check. `/status` is for human troubleshooting only and returns 503 when Telegram is disconnected; do not configure it in cron-job.org.

## Security notes

- Never commit the real `.env` file, the `TG_SESSION` string, or any `.session` files.
- Never run the same Telegram session in two processes at the same time.
- Test administrative features in a dedicated test group before enabling them in a live group.
