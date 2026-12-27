use chrono::Utc;
use core_domain::{EngagementPreset, PlanCheck, PlanCheckStatus};
use uuid::Uuid;

struct TemplateItem {
    phase: &'static str,
    title: &'static str,
    subtitle: &'static str,
    tool_id: Option<&'static str>,
}

/// Generates starting methodology checklist rows for each Engagement preset.
pub fn default_plan_checks(engagement_id: &str, preset: EngagementPreset) -> Vec<PlanCheck> {
    let items: &[TemplateItem] = match preset {
        EngagementPreset::PracticeLab => &[
            TemplateItem {
                phase: "Setup & Verification",
                title: "Confirm isolated lab target is reachable",
                subtitle: "Probe juice-shop:3000 inside the dedicated lab network.",
                tool_id: Some("httpx"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "Map open services & banners on lab host",
                subtitle: "Capture port and service metadata into Files & Logins.",
                tool_id: Some("nmap"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "Enumerate public routes & API paths",
                subtitle: "Inspect discovered endpoints using rate-limited path discovery.",
                tool_id: Some("ffuf"),
            },
            TemplateItem {
                phase: "Checks",
                title: "Run template configuration & exposure checks",
                subtitle: "Execute baseline non-destructive template checks (requires approval).",
                tool_id: Some("nuclei"),
            },
            TemplateItem {
                phase: "Manual Review",
                title: "Open lab in browser & review access controls",
                subtitle: "Inspect user flows, sessions, and API authorization behavior manually.",
                tool_id: None,
            },
        ],
        EngagementPreset::WebAppApi => &[
            TemplateItem {
                phase: "Discovery",
                title: "Subdomain discovery",
                subtitle: "List authorized subdomains within the engagement scope.",
                tool_id: Some("subfinder"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "DNS resolution & record inventory",
                subtitle: "Verify active hosts and CNAME/A/AAAA records inside scope.",
                tool_id: Some("dnsx"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "Live HTTP service & technology fingerprint",
                subtitle: "Identify live web servers, titles, and status codes.",
                tool_id: Some("httpx"),
            },
            TemplateItem {
                phase: "Enumeration",
                title: "Port & service inventory",
                subtitle: "Record exposed TCP services and product metadata.",
                tool_id: Some("nmap"),
            },
            TemplateItem {
                phase: "Active Checks",
                title: "Rate-limited route & endpoint discovery",
                subtitle: "Discover unlinked paths inside scope (requires approval).",
                tool_id: Some("ffuf"),
            },
            TemplateItem {
                phase: "Active Checks",
                title: "Baseline template exposure checks",
                subtitle: "Check known misconfigurations and exposures (requires approval).",
                tool_id: Some("nuclei"),
            },
            TemplateItem {
                phase: "Manual Review",
                title: "Import OpenAPI spec or record test logins",
                subtitle: "Upload API definitions and add scoped test accounts in Files & Logins.",
                tool_id: None,
            },
        ],
        EngagementPreset::ApiOnly => &[
            TemplateItem {
                phase: "Setup",
                title: "Upload OpenAPI 3.0 / 3.1 specification",
                subtitle: "Import API routes automatically in Files & Logins.",
                tool_id: None,
            },
            TemplateItem {
                phase: "Discovery",
                title: "Verify live API gateway & headers",
                subtitle: "Probe target base URL for response headers and status codes.",
                tool_id: Some("httpx"),
            },
            TemplateItem {
                phase: "Active Checks",
                title: "Check undocumented API paths",
                subtitle: "Run rate-limited discovery against the API host (requires approval).",
                tool_id: Some("ffuf"),
            },
            TemplateItem {
                phase: "Active Checks",
                title: "Run API misconfiguration templates",
                subtitle: "Check common exposure and configuration issues (requires approval).",
                tool_id: Some("nuclei"),
            },
        ],
        EngagementPreset::InternalAd => &[
            TemplateItem {
                phase: "Discovery",
                title: "Confirm DNS resolution inside scope",
                subtitle: "Enumerate DNS records strictly within authorized CIDRs.",
                tool_id: Some("dnsx"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "Port & service discovery across scoped subnet",
                subtitle: "Map reachable hosts and service versions inside allowed CIDRs.",
                tool_id: Some("nmap"),
            },
            TemplateItem {
                phase: "Discovery",
                title: "Check internal HTTP/admin portals",
                subtitle: "Identify internal web consoles and API endpoints.",
                tool_id: Some("httpx"),
            },
            TemplateItem {
                phase: "Manual Review",
                title: "Document authorized network boundaries & credentials",
                subtitle: "Store test accounts inside the encrypted Keychain Vault.",
                tool_id: None,
            },
        ],
    };

    let now = Utc::now();
    items
        .iter()
        .enumerate()
        .map(|(idx, item)| PlanCheck {
            id: Uuid::new_v4().to_string(),
            engagement_id: engagement_id.to_string(),
            phase_name: item.phase.to_string(),
            title: item.title.to_string(),
            subtitle: item.subtitle.to_string(),
            tool_id: item.tool_id.map(String::from),
            status: PlanCheckStatus::Queued,
            sort_order: (idx as i32) * 10,
            notes: String::new(),
            last_block_id: None,
            settled_by_user: false,
            updated_at: now,
        })
        .collect()
}
