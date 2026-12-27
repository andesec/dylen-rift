//! What a finished run says about the target.

use core_domain::{Asset, AssetKind, RunOutcome};

use crate::parsers::parse_tool_output;
use crate::registry::SkillOutputFormat;

const REASON_CHARS: usize = 200;

pub struct Reading {
    pub assets: Vec<Asset>,
    pub outcome: RunOutcome,
    /// Why it couldn't check, or what to keep in mind about the outcome.
    pub note: Option<String>,
}

/// Reads a run's results. `results` is what the tool wrote for Rift, `shown` what the terminal
/// showed, and `ended_early` says that someone or something stopped it.
pub fn read_run(
    engagement_id: &str,
    format: SkillOutputFormat,
    exit_code: Option<i32>,
    results: &str,
    shown: &str,
    ended_early: bool,
) -> Reading {
    let assets = parse_tool_output(engagement_id, format, results);
    let couldnt = |note: String| Reading {
        assets: Vec::new(),
        outcome: RunOutcome::CouldntCheck,
        note: Some(note),
    };
    if ended_early {
        return Reading {
            assets,
            outcome: RunOutcome::Incomplete,
            note: None,
        };
    }
    if exit_code != Some(0) {
        let why = last_words(shown);
        if assets.is_empty() {
            return couldnt(why.unwrap_or_else(|| "It ended with an error.".into()));
        }
        return Reading {
            assets,
            outcome: RunOutcome::Incomplete,
            note: why,
        };
    }
    if let Some(note) = silent_failure(format, results, shown, assets.is_empty()) {
        return couldnt(note);
    }
    // A host by itself is what was asked about, not something found on it.
    let found = match format {
        SkillOutputFormat::NmapXml => assets.iter().any(|a| a.kind == AssetKind::Service),
        _ => !assets.is_empty(),
    };
    let note = match format {
        SkillOutputFormat::SubfinderJsonl if !found => {
            Some("The public websites named none. They may not know the domain, or may not have answered.".into())
        }
        _ => None,
    };
    Reading {
        assets,
        outcome: if found {
            RunOutcome::Found
        } else {
            RunOutcome::NothingFound
        },
        note,
    }
}

/// These tools end normally even when the target never answered. That isn't "nothing found".
fn silent_failure(
    format: SkillOutputFormat,
    results: &str,
    shown: &str,
    empty: bool,
) -> Option<String> {
    match format {
        SkillOutputFormat::HttpxJsonl => empty.then(|| {
            "Nothing answered. The target may be down, the port closed, or the address not in scope."
                .into()
        }),
        SkillOutputFormat::DnsxJsonl => empty.then(|| {
            "The name has no address, or its address is outside the scope.".into()
        }),
        SkillOutputFormat::NmapXml => {
            if results.contains("<hosts up=\"0\"") {
                Some("The target didn't answer.".into())
            } else if !results.contains("</nmaprun>") {
                Some("Nmap wrote no complete result.".into())
            } else {
                None
            }
        }
        SkillOutputFormat::FfufJson => {
            if results.trim().is_empty() {
                return Some("ffuf wrote no result.".into());
            }
            // `:: Progress: [4744/4744] :: … :: Errors: 4744 ::`, drawn again and again.
            let progress = shown.lines().rev().find(|line| line.contains("Errors:"))?;
            let errors = number_after(progress, "Errors:")?;
            let tried = number_after(progress, "Progress: [")?;
            (tried > 0 && errors * 2 >= tried).then(|| {
                format!("{errors} of {tried} requests got no answer, so a missing page means nothing.")
            })
        }
        SkillOutputFormat::NucleiJsonl => {
            let lower = shown.to_lowercase();
            if empty && (lower.contains("unresponsive") || lower.contains("[ftl]")) {
                last_words(shown).or_else(|| Some("The target didn't answer.".into()))
            } else {
                None
            }
        }
        SkillOutputFormat::SubfinderJsonl => None,
    }
}

fn number_after(text: &str, label: &str) -> Option<u64> {
    let rest = text.split(label).nth(1)?.trim_start();
    let digits: String = rest.chars().take_while(char::is_ascii_digit).collect();
    digits.parse().ok()
}

/// The last thing a tool said, which is usually why it gave up.
fn last_words(shown: &str) -> Option<String> {
    let line = shown.lines().rev().map(str::trim).find(|line| !line.is_empty())?;
    Some(line.chars().take(REASON_CHARS).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn outcome(format: SkillOutputFormat, exit: i32, results: &str, shown: &str) -> RunOutcome {
        read_run("eng-1", format, Some(exit), results, shown, false).outcome
    }

    #[test]
    fn a_target_that_never_answered_is_not_nothing_found() {
        use SkillOutputFormat::*;
        let closed = r#"<nmaprun><host><address addr="10.0.0.5"/><ports>
            <port protocol="tcp" portid="80"><state state="closed"/><service name="http"/></port>
            </ports></host><runstats><hosts up="1"/></runstats></nmaprun>"#;
        assert_eq!(outcome(NmapXml, 0, closed, ""), RunOutcome::NothingFound);
        let down = r#"<nmaprun><runstats><hosts up="0" down="1"/></runstats></nmaprun>"#;
        assert_eq!(outcome(NmapXml, 0, down, ""), RunOutcome::CouldntCheck);

        let none = r#"{"results":[]}"#;
        let answered = ":: Progress: [4744/4744] :: 15 req/sec :: Errors: 3 ::";
        assert_eq!(outcome(FfufJson, 0, none, answered), RunOutcome::NothingFound);
        let silent = ":: Progress: [4744/4744] :: 15 req/sec :: Errors: 4744 ::";
        assert_eq!(outcome(FfufJson, 0, none, silent), RunOutcome::CouldntCheck);

        assert_eq!(outcome(HttpxJsonl, 0, "", ""), RunOutcome::CouldntCheck);
        assert_eq!(outcome(NucleiJsonl, 1, "", "no templates"), RunOutcome::CouldntCheck);
        assert_eq!(outcome(NucleiJsonl, 0, "", "done"), RunOutcome::NothingFound);
    }

    #[test]
    fn what_a_stopped_run_found_is_kept_and_called_incomplete() {
        let line = r#"{"url":"http://a.test","host":"a.test"}"#;
        let reading = read_run("eng-1", SkillOutputFormat::HttpxJsonl, None, line, "", true);
        assert_eq!(reading.outcome, RunOutcome::Incomplete);
        assert!(!reading.assets.is_empty());
    }
}
