# Anvil · A local workspace for multi-agent projects

[中文首页](../README.md) · [Release notes](releases.md) · [CLI reference](cli-reference.md)

Anvil runs on one computer for one user. It coordinates command-line AI tools you already use. Describe an outcome to Cindy, the planning assistant. Check the scope and approve the workflow before roles start work. Review the files and evidence when they finish.

**Example.** Ask for a CSV export of filtered orders. Once you agree on the fields, one role can implement the export while another designs tests. A third role checks the file against those tests. You decide whether to accept it or request changes.

![Anvil template editor showing parallel implementation and test design, followed by independent review](demo/editor.png)

[Watch the editor switch between steps](demo/editor.gif). The interface shown is in Chinese. The data is fictional.

## Install from source

Use Git, Python 3.11 or later, and Node.js 22.22.2 or later in the 22.x series with npm. Install and sign in to at least one supported CLI, such as Claude Code, Codex CLI or Gemini CLI. Test it separately first.

Anvil stores project state, logs and role files locally. The CLI you choose may send project content to its provider and incur charges. Keep the service on localhost and start with a trusted sample project. Windows process limits do not fully isolate files or network access.

Clone the repository and enter its development folder.

```sh
git clone https://github.com/cai319/anvil.git
cd anvil/dev
```

**macOS or Linux**

```sh
python3 -m venv .venv
source .venv/bin/activate
```

**Windows PowerShell**

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install pywin32
```

**All platforms**

```sh
python -m pip install -r backend/requirements.txt
python -m pip install -e agentcli
npm --prefix frontend ci --include=dev
npm --prefix frontend run build
cd backend
python run_server.py
```

Open [Anvil](http://127.0.0.1:7317). Pair the browser using the secret in `data/auth-token` at the repository root. Keep it private. In a second terminal, open `dev`, activate the same virtual environment and run the following commands.

```sh
anvil init
anvil whoami --json
anvil task list
```

The commands should report your identity and a task list, which may be empty. Verify that a CLI is ready under **运行时** (Runtimes) and that Cindy uses it under **角色工坊** (Roles).

## Try one task

In **任务大厅** (Tasks), choose **新建任务** (New task). Try this request.

> Build a local page with five fictional orders. Filter by status and export only matching rows as CSV. Preserve Chinese characters and commas. Exclude customer contact details. Provide the page, a sample export and independent test results.

Answer Cindy’s questions. Check the brief and use **收件箱** (Inbox) to approve any role proposals and the workflow. If the proposal includes **决策与复核** (Decisions and reviews), check who will compare the CSV with the filtered orders. You can change the reviewer and choose to start the check when the workflow finishes. Open **工作流** (Workflow) to see dependencies and **交付件** (Deliverables) to check the files. Compare the exported rows with the filtered list before accepting.

## Stop, update or remove

Wait for active work to finish. Stop the backend and any separate development server with Ctrl+C. A shutdown can interrupt agent processes. Back up the entire `data/` directory, any custom data paths and the outputs you want to keep outside the checkout.

- To update, review the [migration requirements](operations.md) first. Repeat dependency installation and the frontend build after updating the source. Restart the backend. Never run two instances against the same live database.
- To remove the local installation while keeping data, run `deactivate` and remove `dev/.venv`, `dev/frontend/node_modules` and `dev/frontend/dist`.
- For full removal, verify the backup before deleting the checkout, including `data/` and `log/`. Check for custom paths and remove only instance-specific files under `~/.config/Anvil/runtimes` or `%APPDATA%\Anvil\runtimes`. Clear browser site data for the local address. Separately installed model CLIs stay installed.
