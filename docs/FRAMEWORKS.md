# Framework workspaces

The homepage lists implemented frameworks. LangChain opens at
`/frameworks/langchain`; TrueFoundry opens at `/frameworks/truefoundry`. Each
workspace links to its own `/audit` view. Framework selection happens through
navigation rather than a dropdown that changes the meaning of an existing form.

Each framework gets a `FrameworkSession` with its own lock, active worker,
history, fixture settings, console, live report, and audit reports. Frameworks
can run independently. Browser output and latest-result pointers live under
`output/frameworks/<framework>/`. Downloads validate paths against that directory.
The server copies the latest legacy live and audit batches into the owning
framework on startup when no newer pointer exists. It identifies ownership from
the saved framework configuration or gateway manifest and leaves originals unchanged.

API routes have the same boundary: `/api/frameworks/<framework>/run`, `/state`,
`/audit`, and the relevant result downloads. The route determines the framework;
a conflicting payload or unsupported run type returns an error before starting a
worker. Unscoped launches and unknown framework IDs are rejected. Old page links
such as `/?framework=truefoundry` redirect to the corresponding workspace.

Task, key, model, and gateway connection selections are remembered in browser
session storage under a framework-specific key. API keys and task overrides are
excluded. API keys still travel to workers over stdin.

## Adding an integration

1. Implement its worker and configuration validation. Register the worker in
   `workbench/worker.py` and launch it explicitly in the server. Unknown worker
   names raise an error; they cannot fall through to a baseline run.
2. Add the framework's detector configurations or gateway adapter. Scripted audit
   workers select only configurations with the requested framework ID and reject
   an empty selection. A registry entry alone does not implement a framework.
3. Add a `Framework` entry to `FRAMEWORK_REGISTRY` in `workbench/frameworks.py`,
   specifying its ID, label, UI mode, and supported live and audit run kinds.
   Navigation, page configuration, isolated sessions, and API validation use this
   registry. Add UI fields if its adapter requires a different form.
4. Extend `tests/test_frameworks.py` and the adapter tests. Verify selected task/key
   forwarding, wrong-framework rejection, independent active jobs, downloads,
   restart behavior, and offline transport. Test navigation and downloads in the browser.

`live` mode renders provider/model controls; `gateway` mode renders the current
paired scripted gateway form. These are UI capabilities, while the framework ID
owns the worker state and stored results. Engineering actions are an explicit
registry capability and are currently available from LangChain.
