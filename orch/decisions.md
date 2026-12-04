# Shared conventions for this project

Copied into every worker's worktree before it starts. Keep it short: every
line here is context a worker has to carry.

- Language/runtime: Python 3.12 for the backend, TypeScript + React for the UI.
  The backend is the only place this project's tests live.
- Package manager and how to install (or "none"): Python deps are already in
  .venv (see backend/requirements.txt); Node deps are already in node_modules.
  Never run pip install or npm install, and never add a dependency.
- How to run the tests: `.venv\Scripts\python.exe -m unittest discover -s backend\tests -t backend`
  Tests are stdlib `unittest`, NOT pytest. pytest is not installed and must not
  be assumed.
- How to run the linter/typecheck, if any: none for Python. `npm run check:backend`
  runs compileall if you want a fast syntax check.
- Formatting style: 4-space indent in Python, double-quoted docstrings, type
  hints on new public functions where the file already uses them. Keep new
  helpers small and pure where possible.
- Files nobody may touch: package.json, package-lock.json, backend/requirements.txt,
  electron/, packaging/, and anything under .venv/ or node_modules/.
- Anything a newcomer would get wrong:
  * Tests set ACE_DATA_DIR, ACE_WORKSPACE_DIR and ACE_SECRET_STORE to a temp
    directory BEFORE importing app code, because the app reads them at import
    time. Copy that preamble from an existing test file; do not invent your own.
  * Tests insert `backend/` on sys.path, so imports read `from app.tools import ...`
    rather than `from backend.app.tools import ...`.
  * Every test file must be runnable on its own:
    `.venv\Scripts\python.exe -m unittest backend.tests.<module>`
  * The backend is a Windows desktop app; paths use pathlib, not string joins.
  * There is no network access during tests. Anything that would call a model or
    a cloud provider must be stubbed.
