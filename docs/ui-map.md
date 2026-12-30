# Dylen Rift — UI Map

Maps user-facing screen and surface names to their React components and canonical styles.

| UI Name | Component | Notes |
| :--- | :--- | :--- |
| **Titlebar & Brand Lockup** | `ui/src/App.tsx`, `ui/src/components/BrandMark.tsx` | Sidebar toggle, official manta-with-lightning-rift icon and name, engagement and page name, first allowed target (opens **Scope & rules**), **Shared Terminal** toggle with a dot while the container runs, and **Runtime offline** when no container engine is found. On macOS this bar is the window title bar (window buttons sit inside it); on Windows and Linux it sits below the system title bar. Drag it to move the window. |
| **Sidebar** | `ui/src/App.tsx` | Engagements with their pages, then **Practice labs** and **Settings**. Collapses to a rail of icons, by itself at 1200 px and narrower. The dot beside an engagement shows whether its container runs. |
| **Permission Gate Dock** | `ui/src/components/PermissionGateDock.tsx` | Approval bar shown across every screen: what would run, why the agent wants it, the login it would use, and any warning. `Allow once`, `Deny`, `Allow in this engagement`, `Allow always (in scope)`, `Edit`, and for the agent a field to say what to do instead. A request of the agent is shown whole, as it would go out, and can be allowed once or for the engagement. `Cmd/Ctrl+Enter` allows once, never while typing elsewhere. Names the engagement when it isn't the open one. |
| **Queue** | `ui/src/features/queue/QueueButton.tsx` | Title bar button such as "1 running · 3 waiting". Opens the list: how fast it really goes, what runs and for how long, what waits and why, and the last few that ended. Stop, take out, move up, **Run alongside**, pause, **Start container**. |
| **Pause agent** | `ui/src/App.tsx` | Title bar button while the agent works. It takes no new step; what runs goes on. |
| **Hours banner** | `ui/src/features/queue/HoursBanner.tsx` | Ten minutes before testing hours end while something runs, and when a scan is on hold: **Resume**, **Stop it**, **Change hours**. |
| **Welcome** | `ui/src/features/onboarding/WelcomeView.tsx` | First-run screen checking local container runtime status. |
| **New engagement** | `ui/src/features/setup/NewEngagementView.tsx` | Presets, allowed/excluded targets, test accounts, and container isolation, with **Save & start container** pinned at the bottom. Draft persists across screen switches. |
| **Practice labs** | `ui/src/features/labs/PracticeLabsView.tsx` | Dedicated isolated **OWASP Juice Shop** launcher with **Launch lab**, **Open lab plan**, **Open in browser** (localhost-only), and **Reset lab**. |
| **Plan & checklist** | `ui/src/features/plan/PlanChecklistView.tsx` | Live methodology checklist in collapsible phases, with progress, a status filter, **Add step**, and per step: state icon, **Run**, saved terminal output, and a ⋯ menu (`Mark as done`, `Skip`, `Dead end`, note, `Delete step`). |
| **Chat** | `ui/src/features/chat/ChatView.tsx` | Under each engagement. Chat picker with **New chat**, **Fork** and **Delete**; answers with a line for each lookup and run that opens to show what the model read, with **Show the whole output** for runs; live lines for what the agent runs or waits for; **Try again** after something went wrong and **Continue** after a pause or interruption; message box (`Composer.tsx`) with file attach, `@` mentions, waiting messages, **Stop**, the model menu and the thinking menu (`ModelMenu.tsx`: model, cache share, spend; thinking level). Notices above the box say why a message can't be sent, with **Unlock logins** where that helps. |
| **AI activity** | `ui/src/features/activity/AiActivityView.tsx` | Opened from the model menu. Spend, calls, cache share and failures, then every call with its purpose, model, tokens, cost and time. A row opens its chat. |
| **Files & logins** | `ui/src/features/assets/FilesLoginsView.tsx` | 3 tabs with live counts: **Logins** (password, token or cookie; local-only vault reveal, the one place saved logins are managed), **Files** (isolated `0600` workspace uploads + OpenAPI 3.0/3.1 import), and **Discovered** (hosts, endpoints, services). |
| **Scope & rules** | `ui/src/features/scope/ScopeRulesView.tsx` | Container and firewall check, editable allowed/excluded targets, **Try a target**, speed limit, **Testing hours**, when the agent pauses, tier defaults, active grants revocation, container isolation, **Public lookup sites**, `Local AI only`, **Hide personal data from AI**, **Security log**, and **Delete engagement**. |
| **Tools** | `ui/src/features/tools/ToolsView.tsx` | Per-tool rows (`Subfinder`, `httpx`, `dnsx`, `ffuf`, `Nuclei`, `Nmap`) with an icon for what will happen (runs automatically, asks first, asks every time, including tools already allowed), container version, optional saved login, **Run**, and slide-over **Playbook** drawer. |
| **Side pane** | `ui/src/features/side/SidePane.tsx` | Right of every page of an engagement, with a switch **Terminal** / **HTTP**. Normal, wider or full width. Terminals keep running while HTTP is shown. |
| **HTTP** | `ui/src/features/http/HttpView.tsx` | Every request with its answer. Filter and run picker (`HttpList.tsx`), request and answer as **Readable** or **As it was** (`HttpDetail.tsx`), **Ask in Chat**, **Edit and send**, **Follow** (`Editor.tsx`), **Compare** (`Compare.tsx`), **Clear traffic**. State in `httpStore.ts`. |
| **Shared Terminal** | `ui/src/features/terminal/TerminalPane.tsx` | Multi-tab view in the side pane (`@xterm/xterm` + pooled active-tab WebGL) in the active theme's colors. First the **Runs** tab, where tools run one after the other, with **Stop**, and **Runs 2** and so on for what runs alongside; then the user's own shells, who owns them, and secret-scrubbed **Command Card** history. |
| **Settings** | `ui/src/features/settings/SettingsView.tsx` | 7 Dylen Orbit themes × **Follow system** (default) / Dark / Light, **Monochrome** on top of any theme (off by default), **AI connections**, default container mode, container engine status and socket override, vault protection status, **Desktop alerts**, and Linux graphics fallback. |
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
| Visible text | `ui/src/features/http/VisibleText.tsx` | Text from a target: hidden and direction-changing characters are marked, very long text is shown in steps. |
| Target list | `ui/src/components/TargetList.tsx` | Allowed and excluded targets. |

## Motion

Things that move, open or change state animate in under 220 ms (the progress bar takes 300 ms); page switches are instant. Durations and keyframes live in the Motion section of `ui/src/styles/workbench.css`, use transform and clip only, and are turned off when the system asks for reduced motion.
