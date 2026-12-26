# Dylen Rift — UI Map

Maps user-facing screen and surface names to their React components and canonical styles.

| UI Name | Component | Notes |
| :--- | :--- | :--- |
| **Titlebar & Brand Lockup** | `ui/src/App.tsx`, `ui/src/components/BrandMark.tsx` | Sidebar toggle, official manta-with-lightning-rift icon and name, active scope pill, **Terminal** toggle, and a runtime status pill shown only for **Container running** or **Runtime offline**. On macOS this bar is the window title bar (window buttons sit inside it); on Windows and Linux it sits below the system title bar. Drag it to move the window. |
| **Permission Gate Dock** | `ui/src/components/PermissionGateDock.tsx` | Universal inline approval bar shown across every screen (`Allow once`, `Allow in this engagement`, `Allow always (in scope)`, `Edit`, `Deny`). |
| **Welcome** | `ui/src/features/onboarding/WelcomeView.tsx` | First-run screen checking local container runtime status. |
| **New engagement** | `ui/src/features/setup/NewEngagementView.tsx` | Engagement wizard with presets, allowed/excluded targets, container isolation choice, and initial vault logins. Draft persists across screen switches. |
| **Practice labs** | `ui/src/features/labs/PracticeLabsView.tsx` | Dedicated isolated **OWASP Juice Shop** launcher with **Launch lab**, **Open lab in browser** (localhost-only), and **Reset lab**. |
| **Plan & checklist** | `ui/src/features/plan/PlanChecklistView.tsx` | Live methodology checklist with native progress bar, status filters, manual overrides (`Done`, `Skip`, `Dead end`), notes, `+ Add step`, 1-click **Run**, and jump to saved terminal output. |
| **Files & logins** | `ui/src/features/assets/FilesLoginsView.tsx` | Synced asset counters and 3 tabs: **Credentials** (local-only vault reveal), **Files** (isolated `0600` workspace uploads + OpenAPI 3.0/3.1 import), and **Discovered hosts**. |
| **Scope & rules** | `ui/src/features/scope/ScopeRulesView.tsx` | Editable allowed/excluded target chips, rate limit, testing hours, tier defaults, `Local AI only` toggle, scope tester, active grants revocation, scrubbed audit log, and container/firewall self-test controls. |
| **Tools** | `ui/src/features/tools/ToolsView.tsx` | Per-tool rows (`Subfinder`, `httpx`, `dnsx`, `ffuf`, `Nuclei`, `Nmap`) with live container version/readiness status, individual risk tier badge, optional vault auth selector, **Run**, and slide-over **Playbook** drawer. |
| **Shared Terminal** | `ui/src/features/terminal/TerminalPane.tsx` | Collapsible multi-tab right pane (`@xterm/xterm` + pooled active-tab WebGL), width presets (`S`/`M`/`L`), **Pause / Resume** (`Ctrl+C`), interactive-mode badge, and secret-scrubbed **Command Card** history. |
| **Settings** | `ui/src/features/settings/SettingsView.tsx` | 7 Dylen Orbit themes × **Follow system** (default) / Dark / Light, default container mode, socket override, transparent Vault protection status card, and Linux GPU fallback toggle. |
