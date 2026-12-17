# AGENTS.md — Wanger Security (GroupGuard)

Orientation for AI coding assistants (and humans). The application is `groupguard-v6/` (its code, modules
and tests); `main.py` and `requirements.txt` at the root only start it the way Render is set up (see
`README.md`). CI: `.github/workflows/ci.yml`.

## Branches and deploys

What runs on Render must always be `main`.

1. **Start every change from the latest `origin/main`.** Continuing an older branch or session? First
   `git pull --no-rebase origin main` into it and run the tests.
2. **Only `main` is deployed.** Render deploys `main`; never point it at another branch, and never run a
   branch's code in production with the real `TG_SESSION`.
3. **A finished branch goes to `main` through a pull request at once.** Work never stays only on a branch
   (the owner merges). Before new work, look at the open branches: one whose pull request was merged or
   closed is done; one whose work is still wanted gets `main` merged into it and its pull request.
4. **Secrets never go into the repository** (`API_HASH`, `TG_SESSION`, tokens): only in Render's
   environment variables. `.gitleaks.toml` is the CI's secret scan.
