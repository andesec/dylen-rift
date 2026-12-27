# Dylen Rift — UI Map

Maps user-facing screen and surface names to their React components and canonical styles.

| UI Name | Component | Notes |
| :--- | :--- | :--- |
| **Titlebar & Brand Lockup** | `ui/src/App.tsx`, `ui/src/components/BrandMark.tsx` | Sidebar toggle, official manta-with-lightning-rift icon and name, engagement and page name, first allowed target (opens **Scope & rules**), **Shared Terminal** toggle with a dot while the container runs, and **Runtime offline** when no container engine is found. On macOS this bar is the window title bar (window buttons sit inside it); on Windows and Linux it sits below the system title bar. Drag it to move the window. |
| **Sidebar** | `ui/src/App.tsx` | Engagements with their pages, then **Practice labs** and **Settings**. Collapses to a rail of icons, by itself at 1200 px and narrower. The dot beside an engagement shows whether its container runs. |
| **Permission Gate Dock** | `ui/src/components/PermissionGateDock.tsx` | Universal inline approval bar shown across every screen (`Allow once`, `Deny`, `Allow in this engagement`, `Allow always (in scope)`, `Edit`). `Cmd/Ctrl+Enter` allows once, never while typing elsewhere. Names the engagement when it isn't the open one. |
| **Welcome** | `ui/src/features/onboarding/WelcomeView.tsx` | First-run screen checking local container runtime status. |
| **New engagement** | `ui/src/features/setup/NewEngagementView.tsx` | Presets, allowed/excluded targets, test accounts, container isolation, and starting mode, with **Save & start container** pinned at the bottom. Draft persists across screen switches. |
| **Practice labs** | `ui/src/features/labs/PracticeLabsView.tsx` | Dedicated isolated **OWASP Juice Shop** launcher with **Launch lab**, **Open lab plan**, **Open in browser** (localhost-only), and **Reset lab**. |
| **Plan & checklist** | `ui/src/features/plan/PlanChecklistView.tsx` | Live methodology checklist in collapsible phases, with progress, a status filter, **Add step**, and per step: state icon, **Run**, saved terminal output, and a ⋯ menu (`Mark as done`, `Skip`, `Dead end`, note, `Delete step`). |
| **Chat** | `ui/src/features/chat/ChatView.tsx` | Under each engagement. Chat picker with **New chat**, **Fork** and **Delete**; answers with a line for each lookup that opens to show what was read; message box (`Composer.tsx`) with file attach, `@` mentions, waiting messages, **Stop**, the model menu and the thinking menu (`ModelMenu.tsx`: model, cache share, spend; thinking level). Notices above the box say why a message can't be sent, with **Unlock logins** where that helps. |
| **AI activity** | `ui/src/features/activity/AiActivityView.tsx` | Opened from the model menu. Spend, calls, cache share and failures, then every call with its purpose, model, tokens, cost and time. A row opens its chat. |
| **Files & logins** | `ui/src/features/assets/FilesLoginsView.tsx` | 3 tabs with live counts: **Logins** (local-only vault reveal, the one place saved logins are managed), **Files** (isolated `0600` workspace uploads + OpenAPI 3.0/3.1 import), and **Discovered** (hosts, endpoints, services). |
| **Scope & rules** | `ui/src/features/scope/ScopeRulesView.tsx` | Container and firewall check, editable allowed/excluded targets, **Try a target**, per-run speed limit, tier defaults, active grants revocation, container isolation, `Local AI only`, **Security log**, and **Delete engagement**. |
| **Tools** | `ui/src/features/tools/ToolsView.tsx` | Per-tool rows (`Subfinder`, `httpx`, `dnsx`, `ffuf`, `Nuclei`, `Nmap`) with an icon for what will happen (runs automatically, asks first, asks every time, including tools already allowed), container version, optional saved login, **Run**, and slide-over **Playbook** drawer. |
| **Shared Terminal** | `ui/src/features/terminal/TerminalPane.tsx` | Collapsible multi-tab right pane (`@xterm/xterm` + pooled active-tab WebGL) in the active theme's colors, normal or wide, **Pause / Resume** (`Ctrl+C`), who owns the shell, and secret-scrubbed **Command Card** history. |
| **Settings** | `ui/src/features/settings/SettingsView.tsx` | 7 Dylen Orbit themes × **Follow system** (default) / Dark / Light, **Monochrome** on top of any theme (off by default), **AI connections**, default container mode, container engine status and socket override, vault protection status, and Linux graphics fallback. |
| **AI connections** | `ui/src/features/settings/ConnectionsSection.tsx` | In **Settings**. Add, edit and remove connections (Orbit, OpenRouter, other cloud provider, own server), tick the models to offer with their size, price and where they run, load models again, and choose what **New chats start with**. |

## Shared pieces

| Piece | Component | Use |
| :--- | :--- | :--- |
| Icon button | `ui/src/components/IconButton.tsx` | Icon-only action; its label is also the tooltip. |
| Tooltip | `ui/src/components/TooltipLayer.tsx` | One for the window; any element with `data-tip` shows it on hover and keyboard focus. |
| State icon | `ui/src/components/StateIcon.tsx` | A state at the start of a row. Amber only for "needs you", red for danger. |
| Picker | `ui/src/components/Segmented.tsx` | A few choices side by side; the highlight slides to the chosen one (`ui/src/lib/useSlidingMark.ts`, also used by tab strips). |
| Fold | `ui/src/components/Fold.tsx` | Collapsible group, such as plan phases and the security log. |
| Popover button | `ui/src/components/PopoverButton.tsx` | Quiet text button that shows a choice and opens a list to change it, such as the model and thinking menus. |
| Dismiss | `ui/src/lib/useDismiss.ts` | Closes a menu on a click elsewhere, Escape, scroll or resize. |
| Row menu | `ui/src/components/MenuButton.tsx` | ⋯ with less common actions for a row, each with its icon. |
| Target list | `ui/src/components/TargetList.tsx` | Allowed and excluded targets. |

## Motion

Things that move, open or change state animate in under 220 ms (the progress bar takes 300 ms); page switches are instant. Durations and keyframes live in the Motion section of `ui/src/styles/workbench.css`, use transform and clip only, and are turned off when the system asks for reduced motion.
