//! Replaces personal, health and card data with stand-ins such as `[EMAIL_1]` in what comes from a
//! target, before a model reads it.
//!
//! It recognizes a value by its form, such as an email address, or by the name of the field it is
//! in. A name in running text gets through, so for real data of others only a model on the user's
//! own device is safe. Within an engagement the same value always gets the same stand-in: whether
//! two orders belong to different people is what a tester needs to know.

use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::sync::{LazyLock, Mutex, OnceLock};

use regex::Regex;
use serde::Deserialize;
use zeroize::Zeroizing;

use crate::outbound::{fingerprint, is_hidden, SecretNumbers};

/// Which fields count. The names are written in small letters, without anything between the words.
const FIELDS: &str = include_str!("personal_fields.json");

/// A field that often holds something harmless, such as `name`, counts when there is personal data
/// this close to it.
const BESIDE: usize = 300;
/// A field name also counts at the end of a longer one, such as `billingFirstName`, when it is at
/// least this long.
const LONG_NAME: usize = 8;
const MOST_LIST_ITEMS: usize = 500;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum Kind {
    Email,
    Phone,
    Card,
    CardDetail,
    Iban,
    Name,
    Address,
    BirthDate,
    IdNumber,
    Health,
}

impl Kind {
    fn label(self) -> &'static str {
        match self {
            Self::Email => "EMAIL",
            Self::Phone => "PHONE",
            Self::Card => "CARD",
            Self::CardDetail => "CARD_DETAIL",
            Self::Iban => "IBAN",
            Self::Name => "NAME",
            Self::Address => "ADDRESS",
            Self::BirthDate => "BIRTH_DATE",
            Self::IdNumber => "ID_NUMBER",
            Self::Health => "HEALTH",
        }
    }

    /// The same value written differently has to look the same here.
    fn plain(self, value: &str) -> String {
        let only = |keep: fn(&char) -> bool| value.chars().filter(keep).collect::<String>();
        let plain = match self {
            Self::Phone | Self::Card => only(char::is_ascii_digit),
            Self::Iban => only(char::is_ascii_alphanumeric),
            _ => value.split_whitespace().collect::<Vec<_>>().join(" "),
        };
        if plain.is_empty() { value.to_lowercase() } else { plain.to_lowercase() }
    }
}

#[derive(Deserialize)]
struct FieldLists {
    certain: HashMap<Kind, Vec<String>>,
    beside_others: HashMap<Kind, Vec<String>>,
}

struct FieldNames {
    /// The kind, and whether the name alone is enough.
    known: HashMap<String, (Kind, bool)>,
}

static NAMES: LazyLock<FieldNames> = LazyLock::new(|| {
    let lists: FieldLists = serde_json::from_str(FIELDS).expect("the field list is valid");
    let mut known = HashMap::new();
    for (list, is_certain) in [(lists.certain, true), (lists.beside_others, false)] {
        for (kind, names) in list {
            known.extend(names.into_iter().map(|name| (name, (kind, is_certain))));
        }
    }
    FieldNames { known }
});

/// What a field name says about its value. Understands `first_name`, `user[firstName]` and
/// `billing.first-name`.
fn field_kind(name: &str) -> Option<(Kind, bool)> {
    let last = name.rsplit(['.', '[', ':', '/']).find(|part| part.chars().any(char::is_alphanumeric))?;
    let plain: String =
        last.chars().filter(|c| c.is_alphanumeric()).flat_map(char::to_lowercase).collect();
    NAMES.known.get(&plain).copied().or_else(|| {
        let longer = |(known, (_, is_certain)): &(&String, &(Kind, bool))| {
            *is_certain && known.len() >= LONG_NAME && plain.ends_with(known.as_str())
        };
        // The longest one says most: `cardholdername` over `name`.
        NAMES.known.iter().filter(longer).max_by_key(|(known, _)| known.len()).map(|(_, kind)| *kind)
    })
}

/// A value to hide.
struct Found {
    at: Range<usize>,
    kind: Kind,
    /// As it is meant, without escapes.
    value: String,
}

/// A value in a field with a telling name.
struct Field {
    found: Found,
    is_certain: bool,
}

type Key = Zeroizing<Vec<u8>>;

pub struct PersonalData {
    /// Asked for when there is something to hide, because the key store may ask the user.
    get_key: Box<dyn Fn() -> Option<Key> + Send + Sync>,
    key: OnceLock<Option<Key>>,
    numbers: SecretNumbers,
    /// Whether a value stays readable, such as the user name of a test account.
    keep: Box<dyn Fn(&str) -> bool + Send + Sync>,
    seen: Mutex<HashMap<(Kind, String), String>>,
}

impl PersonalData {
    /// Without a key, stand-ins have no number: `[EMAIL]`. The value is hidden all the same.
    pub fn new(
        get_key: impl Fn() -> Option<Key> + Send + Sync + 'static,
        numbers: SecretNumbers,
        keep: impl Fn(&str) -> bool + Send + Sync + 'static,
    ) -> Self {
        Self {
            get_key: Box::new(get_key),
            key: OnceLock::new(),
            numbers,
            keep: Box::new(keep),
            seen: Mutex::default(),
        }
    }

    /// Hiding a second time changes nothing.
    pub fn hide(&self, text: &str) -> String {
        let mut clean = String::with_capacity(text.len());
        let mut from = 0;
        for found in self.find(text) {
            clean.push_str(&text[from..found.at.start]);
            clean.push_str(&self.stand_in(found.kind, &found.value));
            from = found.at.end;
        }
        clean.push_str(&text[from..]);
        clean
    }

    /// Everything to hide, in order and without overlaps.
    fn find(&self, text: &str) -> Vec<Found> {
        let mut by_form = Vec::new();
        find_emails(text, &mut by_form);
        find_phones(text, &mut by_form);
        find_cards(text, &mut by_form);
        find_ibans(text, &mut by_form);

        let mut fields = Vec::new();
        // Where a name says that a person is described, whatever its value is.
        let mut near: Vec<usize> = by_form.iter().map(|found| found.at.start).collect();
        find_in_json(text, &mut fields, &mut near);
        find_in_forms(text, &mut fields);
        find_in_markup(text, &mut fields);
        near.extend(fields.iter().filter(|f| f.is_certain).map(|f| f.found.at.start));
        near.sort_unstable();
        let is_beside = |at: usize| {
            let next = near.partition_point(|other| *other < at);
            let close = |index: usize| near.get(index).is_some_and(|other| other.abs_diff(at) <= BESIDE);
            close(next) || next.checked_sub(1).is_some_and(close)
        };

        let places: HashSet<Range<usize>> = by_form.iter().map(|found| found.at.clone()).collect();
        let mut all: Vec<Found> = fields
            .into_iter()
            .filter(|field| field.is_certain || is_beside(field.found.at.start))
            .map(|field| field.found)
            .filter(|found| {
                let value = found.value.trim();
                !value.is_empty() && !is_hidden(value) && !(self.keep)(value)
            })
            // An address in a field called `name` is still an address.
            .filter(|found| !places.contains(&found.at))
            .collect();
        all.extend(by_form.into_iter().filter(|found| !(self.keep)(found.value.trim())));
        // What starts first and reaches furthest wins.
        all.sort_by_key(|found| (found.at.start, std::cmp::Reverse(found.at.end)));
        let mut end = 0;
        all.retain(|found| {
            let is_free = found.at.start >= end;
            if is_free {
                end = found.at.end;
            }
            is_free
        });
        all
    }

    fn stand_in(&self, kind: Kind, value: &str) -> String {
        let label = kind.label();
        let plain = kind.plain(value);
        let mut seen = self.seen.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        seen.entry((kind, plain.clone()))
            .or_insert_with(|| {
                let key = self.key.get_or_init(|| (self.get_key)());
                let number = key.as_ref().and_then(|key| {
                    (self.numbers)(label, &fingerprint(key, &format!("{label}:{plain}")))
                });
                match number {
                    Some(number) => format!("[{label}_{number}]"),
                    None => format!("[{label}]"),
                }
            })
            .clone()
    }
}

// --- By their form ---

/// The start of an address, and how `@` can be written.
static EMAIL: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)(?P<user>(?:[\p{L}\p{N}._+'-]|%2b)+)(?:@|%40|\\+u0040|&#64;|&commat;)(?P<host>(?:[\p{L}\p{N}](?:[\p{L}\p{N}-]*[\p{L}\p{N}])?\.)+\p{L}{2,24})",
    )
    .expect("valid email pattern")
});

/// `logo@2x.png` is a picture.
const PICTURES: [&str; 8] = ["png", "jpg", "jpeg", "gif", "svg", "webp", "avif", "ico"];

fn find_emails(text: &str, all: &mut Vec<Found>) {
    for found in EMAIL.captures_iter(text) {
        let (whole, user, host) = (found.get(0).expect("a match"), &found["user"], &found["host"]);
        let ending = host.rsplit('.').next().unwrap_or_default().to_lowercase();
        if PICTURES.contains(&ending.as_str()) {
            continue;
        }
        // The `n` of an escaped line end isn't part of the address.
        let escaped = backslashes_before(text, whole.start()) % 2 == 1
            && user.starts_with(['n', 'r', 't', 'b', 'f']);
        // Nor are the two digits of a character such as `%3A`.
        let encoded = text[..whole.start()].ends_with('%')
            && user.bytes().take(2).filter(u8::is_ascii_hexdigit).count() == 2;
        let user = &user[if encoded { 2 } else { usize::from(escaped) }..];
        let clean = user.trim_start_matches(['.', '\'', '-', '+']);
        if clean.is_empty() {
            continue;
        }
        let start = whole.start() + found["user"].len() - clean.len();
        let user = clean.replace("%2b", "+").replace("%2B", "+");
        all.push(Found {
            at: start..whole.end(),
            kind: Kind::Email,
            value: format!("{user}@{host}"),
        });
    }
}

static PHONE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)(?:\+|%2b|\\+u002b|&#43;)(?P<number>\(?[1-9](?:(?:[ .\-/+]|%20|\)[ \-]?| ?\()?[0-9]){7,14})",
    )
    .expect("valid phone pattern")
});

fn find_phones(text: &str, all: &mut Vec<Found>) {
    for found in PHONE.captures_iter(text) {
        let whole = found.get(0).expect("a match");
        if touches_word(text, &whole.range()) {
            continue;
        }
        all.push(Found {
            at: whole.range(),
            kind: Kind::Phone,
            value: found["number"].replace("%20", " "),
        });
    }
}

static DIGITS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[0-9](?:(?:[ \-+]|%20)?[0-9]){12,}").expect("valid card pattern")
});

fn find_cards(text: &str, all: &mut Vec<Found>) {
    for run in DIGITS.find_iter(text) {
        // Groups of digits, and where they are. Other numbers can stand next to a card's.
        let mut groups: Vec<(Range<usize>, String)> = Vec::new();
        let mut rest = run.as_str();
        while !rest.is_empty() {
            let at = run.end() - rest.len();
            let count = rest.bytes().take_while(u8::is_ascii_digit).count();
            groups.push((at..at + count, rest[..count].to_string()));
            rest = &rest[count..];
            rest = rest.strip_prefix("%20").unwrap_or_else(|| rest.get(1..).unwrap_or_default());
        }
        let mut first = 0;
        while first < groups.len() {
            let mut digits = String::new();
            let mut card = None;
            for (index, (at, group)) in groups.iter().enumerate().skip(first) {
                digits.push_str(group);
                if digits.len() > 19 {
                    break;
                }
                let at = groups[first].0.start..at.end;
                if is_card(&digits) && !touches_word(text, &at) && !is_decimal(text, &at) {
                    card = Some((index, at, digits.clone()));
                }
            }
            first = match card {
                Some((index, at, value)) => {
                    all.push(Found { at, kind: Kind::Card, value });
                    index + 1
                }
                None => first + 1,
            };
        }
    }
}

/// Whether a card network gives out such a number and its check digit is right.
fn is_card(digits: &str) -> bool {
    let start = |count: usize| digits.get(..count).and_then(|d| d.parse::<u32>().ok()).unwrap_or(0);
    let known = match digits.len() {
        13 => start(1) == 4,
        14 => matches!(start(2), 36 | 38 | 39) || matches!(start(3), 300..=305),
        15 => matches!(start(2), 34 | 37),
        16..=19 => {
            matches!(start(1), 4)
                || matches!(start(2), 50..=58 | 62 | 65 | 67)
                || matches!(start(3), 644..=649)
                || matches!(start(4), 2221..=2720 | 3528..=3589 | 6011)
        }
        _ => false,
    };
    let sum: u32 = digits
        .bytes()
        .rev()
        .enumerate()
        .map(|(place, digit)| {
            let digit = u32::from(digit - b'0') * if place % 2 == 1 { 2 } else { 1 };
            if digit > 9 { digit - 9 } else { digit }
        })
        .sum();
    known && sum % 10 == 0
}

/// `0.4111111111111111` is a fraction.
fn is_decimal(text: &str, at: &Range<usize>) -> bool {
    let bytes = text.as_bytes();
    let digit = |index: usize| bytes.get(index).is_some_and(u8::is_ascii_digit);
    (at.start >= 1 && bytes[at.start - 1] == b'.')
        || (bytes.get(at.end) == Some(&b'.') && digit(at.end + 1))
}

/// How long an account number is in each country.
const IBAN_LENGTHS: &str = "AD24 AE23 AL28 AT20 AZ28 BA20 BE16 BG22 BH22 BR29 BY28 CH21 CR22 CY28 \
    CZ24 DE22 DK18 DO28 EE20 EG29 ES24 FI18 FO18 FR27 GB22 GE22 GI23 GL18 GR27 GT28 HR21 HU28 IE22 \
    IL23 IQ23 IS26 IT27 JO30 KW30 KZ20 LB28 LC32 LI21 LT20 LU20 LV21 MC27 MD24 ME22 MK19 MR27 MT31 \
    MU30 NL18 NO15 PK24 PL28 PS29 PT25 QA29 RO24 RS22 SA24 SC31 SE24 SI19 SK24 SM27 ST25 SV28 TL23 \
    TN24 TR26 UA29 VA22 VG24 XK20";

static IBAN_START: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?i)\b[a-z]{2}[0-9]{2}").expect("valid IBAN pattern"));

fn find_ibans(text: &str, all: &mut Vec<Found>) {
    for start in IBAN_START.find_iter(text) {
        let country = start.as_str()[..2].to_ascii_uppercase();
        let length = IBAN_LENGTHS
            .split_whitespace()
            .find_map(|entry| entry.strip_prefix(country.as_str()))
            .and_then(|length| length.parse::<usize>().ok());
        let Some(length) = length else { continue };
        let mut number = String::new();
        let mut end = start.start();
        let mut was_space = false;
        for c in text[start.start()..].chars() {
            match c {
                c if c.is_ascii_alphanumeric() => number.push(c.to_ascii_uppercase()),
                ' ' if !was_space => {}
                _ => break,
            }
            was_space = c == ' ';
            end += 1;
            if number.len() == length {
                break;
            }
        }
        let at = start.start()..end;
        if number.len() == length && has_right_checksum(&number) && !touches_word(text, &at) {
            all.push(Found { at, kind: Kind::Iban, value: number });
        }
    }
}

fn has_right_checksum(iban: &str) -> bool {
    let moved = iban[4..].bytes().chain(iban[..4].bytes());
    let rest = moved.fold(0_u32, |rest, byte| match byte {
        b'0'..=b'9' => (rest * 10 + u32::from(byte - b'0')) % 97,
        _ => (rest * 100 + u32::from(byte - b'A') + 10) % 97,
    });
    rest == 1
}

/// Whether a letter or digit follows or comes before, so that this is only a part of something.
fn touches_word(text: &str, at: &Range<usize>) -> bool {
    let is_word = |c: char| c.is_alphanumeric() || c == '_';
    let before = text[..at.start].chars().next_back();
    // `\n`, `%20` and the like end in a letter or digit, but aren't part of a word.
    let head = &text.as_bytes()[..at.start];
    let escaped = matches!(head, [.., b'\\', b'n' | b'r' | b't'] | [.., b'%', _, _]);
    (before.is_some_and(is_word) && !escaped) || text[at.end..].chars().next().is_some_and(is_word)
}

// --- By the name of their field ---

fn backslashes_before(text: &str, at: usize) -> usize {
    text.as_bytes()[..at].iter().rev().take_while(|byte| **byte == b'\\').count()
}

static JSON_KEY: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"(?P<lead>\\*)"(?P<name>[^"\\\r\n]{1,80})\\*"\s*:\s*"#).expect("valid key pattern")
});

/// Finds fields in JSON, also when it is only a part, or is itself text inside of JSON.
fn find_in_json(text: &str, fields: &mut Vec<Field>, near: &mut Vec<usize>) {
    for key in JSON_KEY.captures_iter(text) {
        let Some((kind, is_certain)) = field_kind(&key["name"]) else { continue };
        let whole = key.get(0).expect("a match");
        let lead = key["lead"].len();
        let mut at = whole.end();
        let is_list = text[at..].starts_with('[');
        if is_certain && text[at..].starts_with('{') {
            near.push(at);
        }
        if is_list {
            at += 1;
        }
        for _ in 0..if is_list { MOST_LIST_ITEMS } else { 1 } {
            at += text[at..].len() - text[at..].trim_start().len();
            let Some((value, after)) = json_value(text, at, lead) else { break };
            let found = Found {
                kind,
                value: unescaped(&text[value.clone()]),
                at: value,
            };
            fields.push(Field { found, is_certain });
            at = after + (text[after..].len() - text[after..].trim_start().len());
            if !text[at..].starts_with(',') {
                break;
            }
            at += 1;
        }
    }
}

/// The text or number that starts at `at`, and where it is over. `lead` backslashes stand before
/// each quote when the JSON is inside of other JSON.
fn json_value(text: &str, at: usize, lead: usize) -> Option<(Range<usize>, usize)> {
    let rest = &text[at..];
    let backslashes = rest.bytes().take_while(|byte| *byte == b'\\').count();
    if backslashes == lead && rest[lead..].starts_with('"') {
        let start = at + lead + 1;
        for (offset, _) in text[start..].match_indices('"') {
            let quote = start + offset;
            let before = backslashes_before(text, quote).min(quote - start);
            // Quotes inside the text have more in front of them.
            if before % (2 * (lead + 1)) == lead {
                return Some((start..quote - lead, quote + 1));
            }
        }
        // It was cut off. What there is of it is hidden, too.
        let end = text[start..].find(['\r', '\n']).map_or(text.len(), |offset| start + offset);
        return Some((start..end, end));
    }
    let count = rest.bytes().take_while(|b| b.is_ascii_digit() || matches!(b, b'-' | b'.')).count();
    (count > 0).then(|| (at..at + count, at + count))
}

/// The text as it is meant, however many times it was put into JSON.
fn unescaped(text: &str) -> String {
    let mut text = text.to_string();
    while text.contains('\\') {
        match serde_json::from_str::<String>(&format!("\"{text}\"")) {
            Ok(plain) if plain != text => text = plain,
            _ => break,
        }
    }
    text
}

static FORM_FIELD: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?:^|[?&\s"'\\;])(?P<name>[A-Za-z0-9_.\-\[\]%]{1,80})=(?P<value>[^&\s"'<>#;\\]+)"#,
    )
    .expect("valid form pattern")
});

static FORM_PART: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r#"(?si)form-data;[^\n]*?\bname="(?P<name>[^"\n]*)"[^\n]*\n(?:[^\r\n]+\r?\n)*\r?\n(?P<value>.*?)\r?\n--"#,
    )
    .expect("valid form part pattern")
});

/// Finds fields in form data and in the query of an address.
fn find_in_forms(text: &str, fields: &mut Vec<Field>) {
    for (pattern, is_encoded) in [(&FORM_FIELD, true), (&FORM_PART, false)] {
        for found in pattern.captures_iter(text) {
            let name = percent_decoded(&found["name"]);
            let Some((kind, is_certain)) = field_kind(&name) else { continue };
            let value = found.name("value").expect("the pattern has a value");
            let plain = if is_encoded {
                percent_decoded(&value.as_str().replace('+', " "))
            } else {
                value.as_str().to_string()
            };
            let found = Found { at: value.range(), kind, value: plain };
            fields.push(Field { found, is_certain });
        }
    }
}

fn percent_decoded(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let hex = |index: usize| bytes.get(index).and_then(|b| (*b as char).to_digit(16));
        match (bytes[at], hex(at + 1), hex(at + 2)) {
            (b'%', Some(high), Some(low)) => {
                out.push((high * 16 + low) as u8);
                at += 3;
            }
            (byte, _, _) => {
                out.push(byte);
                at += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

static ELEMENT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"<(?P<name>[A-Za-z_][\w.\-:]{0,80})(?:\s[^<>]*)?>(?P<value>[^<>]+)</")
        .expect("valid element pattern")
});

/// Inputs and text areas are named by an attribute.
static INPUT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)<(?:input|textarea)\b(?P<attributes>[^<>]*)>(?P<inside>[^<]*)")
        .expect("valid input pattern")
});

static ATTRIBUTE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r#"\s(?P<name>[A-Za-z_][\w.\-:]*)\s*=\s*(?:"(?P<double>[^"<>]*)"|'(?P<single>[^'<>]*)')"#)
        .expect("valid attribute pattern")
});

/// Finds fields in XML and in the inputs of a web page.
fn find_in_markup(text: &str, fields: &mut Vec<Field>) {
    let mut add = |at: Range<usize>, (kind, is_certain): (Kind, bool)| {
        let found = Found { value: without_entities(&text[at.clone()]), at, kind };
        fields.push(Field { found, is_certain });
    };
    for element in ELEMENT.captures_iter(text) {
        if let Some(kind) = field_kind(&element["name"]) {
            add(element.name("value").expect("the pattern has a value").range(), kind);
        }
    }
    for attribute in ATTRIBUTE.captures_iter(text) {
        // `name="email"` names a field, not a person.
        if let Some(kind) = field_kind(&attribute["name"]).filter(|(_, is_certain)| *is_certain) {
            let value = attribute.name("double").or(attribute.name("single"));
            add(value.expect("one of the two matched").range(), kind);
        }
    }
    for input in INPUT.captures_iter(text) {
        let attributes = input.name("attributes").expect("the pattern has attributes");
        let mut kind = None;
        let mut value = None;
        for attribute in ATTRIBUTE.captures_iter(attributes.as_str()) {
            let of = attribute.name("double").or(attribute.name("single"));
            let of = of.expect("one of the two matched");
            match attribute["name"].to_ascii_lowercase().as_str() {
                "name" | "id" | "autocomplete" => {
                    // A name that is enough by itself counts more than one that isn't.
                    kind = [kind, field_kind(of.as_str())]
                        .into_iter()
                        .flatten()
                        .max_by_key(|(_, is_certain)| *is_certain);
                }
                "value" => {
                    let start = attributes.start();
                    value = Some(start + of.start()..start + of.end());
                }
                _ => {}
            }
        }
        let Some(kind) = kind else { continue };
        if let Some(value) = value {
            add(value, kind);
        }
        let inside = input.name("inside").expect("the pattern has an inside");
        if input[0][1..].to_ascii_lowercase().starts_with("textarea") {
            add(inside.range(), kind);
        }
    }
}

fn without_entities(text: &str) -> String {
    text.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&#x27;", "'")
        .replace("&amp;", "&")
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use serde_json::json;

    use super::*;

    fn personal() -> PersonalData {
        let known: Mutex<HashMap<String, Vec<String>>> = Mutex::default();
        let numbers: SecretNumbers = Arc::new(move |kind: &str, fingerprint: &str| {
            let mut known = known.lock().unwrap();
            let of_kind = known.entry(kind.to_string()).or_default();
            let at = of_kind.iter().position(|f| f == fingerprint).unwrap_or_else(|| {
                of_kind.push(fingerprint.to_string());
                of_kind.len() - 1
            });
            Some(at as u32 + 1)
        });
        PersonalData::new(
            || Some(Zeroizing::new(b"key".to_vec())),
            numbers,
            |value| value.eq_ignore_ascii_case("tester@acme.test") || value == "shop.example",
        )
    }

    const HIDDEN: [&str; 12] = [
        "Amina", "Rahman", "amina.r@mail.example", "300 555", "Garden Road", "1987", "AB1234567",
        "4111", "GB82", "737", "Asthma", "Salbutamol",
    ];

    fn assert_hidden(clean: &str) {
        for value in HIDDEN {
            assert!(!clean.contains(value), "{value} in {clean}");
        }
        assert_eq!(personal().hide(clean), clean, "a second pass");
    }

    #[test]
    fn personal_data_is_hidden_wherever_it_has_a_field() {
        let record = json!({
            "orderId": 104, "userId": 7, "city": "Lahore", "country": "Pakistan",
            "customer": { "firstName": "Amina", "last_name": "Rahman", "email": "amina.r@mail.example",
                "phone": "+92 300 5550123", "dateOfBirth": "1987-03-02", "passportNumber": "AB1234567" },
            "billing": { "streetAddress": "12 Garden Road", "card": "4111 1111 1111 1111", "cvv": 737,
                "iban": "GB82 WEST 1234 5698 7654 32" },
            "diagnosis": "Asthma", "medications": ["Salbutamol", "Salbutamol 2"],
        });
        for text in [
            record.to_string(),
            serde_json::to_string_pretty(&record).unwrap(),
            json!({ "body": record.to_string() }).to_string(),
            json!({ "outer": json!({ "body": record.to_string() }).to_string() }).to_string(),
        ] {
            let clean = personal().hide(&text);
            assert_hidden(&clean);
            for kept in ["104", "Lahore", "Pakistan", "[EMAIL_1]", "[CARD_1]", "[NAME_2]"] {
                assert!(clean.contains(kept), "{kept} not in {clean}");
            }
        }

        let form = "id=104&first_name=Amina&user%5Blast_name%5D=Rahman&email=amina.r%40mail.example\
                    &phone=%2B92+300+5550123&street=12+Garden+Road&dob=1987-03-02&city=Lahore\
                    &passport=AB1234567&card=4111111111111111&cvc=737&iban=GB82WEST12345698765432\
                    &diagnosis=Asthma&medication=Salbutamol";
        let clean = personal().hide(form);
        assert_hidden(&clean);
        assert!(clean.starts_with("id=104&") && clean.contains("&city=Lahore&"), "{clean}");

        let page = r#"<input type="hidden" name="orderId" value="104">
            <input name="firstName" value="Amina"><input value='Rahman' id='last-name'>
            <input type="email" name="email" value="amina.r@mail.example">
            <input name="tel" value="+92-300-5550123"><textarea name="street">12 Garden Road</textarea>
            <input autocomplete="bday" name="x1" value="1987-03-02"><input name="passport" value="AB1234567">
            <input name="cc" value="4111-1111-1111-1111"><input name="cvv" value="737">
            <diagnosis>Asthma</diagnosis><ns:medication code="1">Salbutamol</ns:medication>"#;
        let clean = personal().hide(page);
        assert_hidden(&clean);
        assert!(clean.contains(r#"name="orderId" value="104""#), "{clean}");
        assert!(clean.contains(r#"name="firstName""#), "{clean}");

        let part = "--x\r\nContent-Disposition: form-data; name=\"lastName\"\r\n\r\nRahman\r\n--x--";
        assert!(personal().hide(part).contains("\r\n\r\n[NAME_1]\r\n--x--"));
    }

    #[test]
    fn equal_values_get_equal_stand_ins_and_others_dont() {
        let personal = personal();
        let first = personal.hide(r#"{"email":"Amina@Mail.example","fullName":"José  Ali"}"#);
        assert_eq!(first, r#"{"email":"[EMAIL_1]","fullName":"[NAME_1]"}"#);
        let again = personal.hide(
            r#"mail amina@mail.example or amina\u0040mail.example, {"fullName":"JOS\u00c9 Ali"}"#,
        );
        assert_eq!(again, r#"mail [EMAIL_1] or [EMAIL_1], {"fullName":"[NAME_1]"}"#);
        assert_eq!(personal.hide("omar@mail.example"), "[EMAIL_2]");
        assert_eq!(personal.hide(r#"{"a":"x\namina@mail.example"}"#), r#"{"a":"x\n[EMAIL_1]"}"#);
        assert_eq!(
            personal.hide("4111111111111111 4111-1111-1111-1111 5555 5555 5555 4444 2026"),
            "[CARD_1] [CARD_1] [CARD_2] 2026"
        );
    }

    #[test]
    fn what_a_tester_needs_stays() {
        let personal = personal();
        for text in [
            r#"{"id":104,"orderId":"5267-f73dcd000abcc353","userId":22,"name":"Apple Juice","price":1.99}"#,
            r#"{"login":"tester@acme.test","name":"shop.example"}"#,
            r#"{"firstName":null,"phone":"","hasPhone":true}"#,
            "4111111111111112 1735488000123 0.4111111111111111 d41d8cd98f00b204e9800998ecf8427e",
            "GET /img/logo@2x.png HTTP/1.1\r\nHost: shop.example\r\nDate: Tue, 29 Dec 2026 10:00:00 +0000",
            "nmap -p 80,443 10.0.0.1 && curl 'http://shop.example/?q=a+12345678901'",
            "[EMAIL_1] {\"phone\":\"[PHONE_3]\",\"firstName\":\"[REDACTED_JWT]\"}",
        ] {
            assert_eq!(personal.hide(text), text);
        }
        // A product's name stays, a person's doesn't.
        let person = r#"{"name":"Amina","email":"amina@mail.example"}"#;
        assert_eq!(personal.hide(person), r#"{"name":"[NAME_1]","email":"[EMAIL_1]"}"#);
    }

    #[test]
    fn a_value_that_was_cut_off_is_hidden_and_so_is_everything_without_a_key() {
        assert_eq!(personal().hide(r#"{"lastName":"Rahm"#), r#"{"lastName":"[NAME_1]"#);
        let locked = PersonalData::new(|| None, Arc::new(|_: &str, _: &str| Some(1)), |_| false);
        assert_eq!(locked.hide("a@mail.example b@mail.example"), "[EMAIL] [EMAIL]");
        assert_eq!(locked.hide(r#"{"phone":"[PHONE]"}"#), r#"{"phone":"[PHONE]"}"#);
    }
}
