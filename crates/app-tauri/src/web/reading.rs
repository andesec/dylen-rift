//! Makes kept messages readable: takes chunks apart, unpacks, indents JSON, and compares answers.

use std::io::Read;
use std::time::{Duration, Instant};

use core_domain::{BodyKind, Captured, ComparedLine, ComparedPart, HttpText};
use flate2::read::{DeflateDecoder, MultiGzDecoder, ZlibDecoder};
use serde::de::IgnoredAny;
use similar::{capture_diff_slices_deadline, Algorithm, DiffOp};

/// A small body can unpack to an endless one.
const UNPACKED: usize = 16 * 1024 * 1024;
/// JSON that is nothing but brackets grows a lot when it is indented. Beyond this it stays as is.
const INDENTED: usize = 2 * UNPACKED;
/// A body can be packed several times over. More than this makes no sense.
const LAYERS: usize = 4;
/// Longer answers are only compared by size and content.
const COMPARED: usize = 2 * 1024 * 1024;
const COMPARED_LINES: usize = 20_000;
/// Longer lines are marked as a whole.
const COMPARED_LINE: usize = 20_000;
/// After this, comparing stops looking for the smallest difference and takes the one it has.
const PATIENCE: Duration = Duration::from_secs(2);

/// The value of a header. Several of the same name are joined, as HTTP says.
pub fn header(head: &[u8], name: &str) -> Option<String> {
    let values: Vec<String> = head
        .split(|byte| *byte == b'\n')
        .skip(1)
        .map(<[u8]>::trim_ascii)
        .take_while(|line| !line.is_empty())
        .filter_map(|line| {
            let colon = line.iter().position(|byte| *byte == b':')?;
            line[..colon]
                .trim_ascii()
                .eq_ignore_ascii_case(name.as_bytes())
                .then(|| String::from_utf8_lossy(line[colon + 1..].trim_ascii()).into_owned())
        })
        .collect();
    (!values.is_empty()).then(|| values.join(", "))
}

/// The body without the sizes a server puts between its chunks. One that isn't as announced stays
/// as it is.
pub fn without_chunks(head: &[u8], body: Captured) -> Captured {
    let chunked = header(head, "transfer-encoding")
        .is_some_and(|value| value.to_ascii_lowercase().contains("chunked"));
    if !chunked || body.bytes.is_empty() {
        return body;
    }
    let Some(bytes) = join_chunks(&body.bytes) else {
        return body;
    };
    if body.bytes.len() as u64 >= body.size {
        return Captured::whole(bytes);
    }
    // How long it really was is only known with the sizes in between.
    let size = body.size.max(bytes.len() as u64 + 1);
    Captured { bytes, size }
}

fn join_chunks(bytes: &[u8]) -> Option<Vec<u8>> {
    let mut joined = Vec::with_capacity(bytes.len());
    let mut rest = bytes;
    let mut first = true;
    while !rest.is_empty() {
        let Some(end) = rest.iter().position(|byte| *byte == b'\n') else {
            // Cut off in the middle of a size.
            return (!first).then_some(joined);
        };
        let digits = rest[..end].split(|byte| *byte == b';').next()?.trim_ascii();
        let size = usize::from_str_radix(std::str::from_utf8(digits).ok()?, 16).ok()?;
        rest = &rest[end + 1..];
        first = false;
        if size == 0 {
            break;
        }
        let there = size.min(rest.len());
        joined.extend_from_slice(&rest[..there]);
        rest = &rest[there..];
        if rest.is_empty() || rest == b"\r" {
            break;
        }
        rest = rest.strip_prefix(b"\r\n").or_else(|| rest.strip_prefix(b"\n"))?;
    }
    Some(joined)
}

struct Unpacked {
    bytes: Vec<u8>,
    /// False when it broke off or was longer than allowed.
    whole: bool,
}

/// `None` when it isn't packed, or in a way that can't be read.
fn unpacked(head: &[u8], bytes: &[u8]) -> Option<Unpacked> {
    let encodings = header(head, "content-encoding")?.to_ascii_lowercase();
    let layers: Vec<&str> = encodings
        .split(',')
        .map(str::trim)
        .filter(|layer| !layer.is_empty() && *layer != "identity")
        .collect();
    if layers.is_empty() || layers.len() > LAYERS {
        return None;
    }
    let mut now = Unpacked { bytes: bytes.to_vec(), whole: true };
    for layer in layers.iter().rev() {
        // The target decides what is in here, so a decoder that trips over it must not take the
        // rest down with it.
        let next = std::panic::catch_unwind(|| unpack(layer, &now.bytes)).ok()??;
        now = Unpacked { bytes: next.bytes, whole: now.whole && next.whole };
    }
    Some(now)
}

fn unpack(layer: &str, bytes: &[u8]) -> Option<Unpacked> {
    match layer {
        "gzip" | "x-gzip" => read_some(MultiGzDecoder::new(bytes)),
        // Servers disagree on what this means.
        "deflate" => {
            read_some(ZlibDecoder::new(bytes)).or_else(|| read_some(DeflateDecoder::new(bytes)))
        }
        "br" => read_some(brotli::Decompressor::new(bytes, 4096)),
        "zstd" => read_some(
            ruzstd::decoding::StreamingDecoder::new_with_max_window_size(bytes, UNPACKED as u64)
                .ok()?,
        ),
        _ => None,
    }
}

/// What can be read, up to the limit. `None` when nothing can.
fn read_some(mut from: impl Read) -> Option<Unpacked> {
    let mut bytes = Vec::new();
    let mut part = [0u8; 16 * 1024];
    loop {
        match from.read(&mut part) {
            Ok(0) => return Some(Unpacked { bytes, whole: true }),
            Ok(count) => {
                let room = UNPACKED - bytes.len();
                bytes.extend_from_slice(&part[..count.min(room)]);
                if count > room {
                    return Some(Unpacked { bytes, whole: false });
                }
            }
            Err(_) if bytes.is_empty() => return None,
            Err(_) => return Some(Unpacked { bytes, whole: false }),
        }
    }
}

/// Unpacked length and number of words. Together with the code and the size they tell whether two
/// error pages look alike.
pub fn length_and_words(head: &[u8], body: &[u8]) -> (u64, u64) {
    let unpacked = unpacked(head, body);
    let plain = unpacked.as_ref().map_or(body, |unpacked| unpacked.bytes.as_slice());
    let words = plain
        .split(|byte| byte.is_ascii_whitespace())
        .filter(|word| !word.is_empty())
        .count();
    (plain.len() as u64, words as u64)
}

pub fn text_of(head: &[u8], body: &Captured) -> HttpText {
    let shown_head = String::from_utf8_lossy(head).replace("\r\n", "\n");
    let mut text = HttpText {
        head: shown_head.trim_end_matches('\n').to_string(),
        body: String::new(),
        readable: String::new(),
        kind: BodyKind::Empty,
        size: body.size,
        shortened: (body.bytes.len() as u64) < body.size,
    };
    if body.bytes.is_empty() {
        return text;
    }
    let unpacked = unpacked(head, &body.bytes);
    let plain = unpacked.as_ref().map_or(&body.bytes[..], |unpacked| &unpacked.bytes[..]);
    text.shortened |= unpacked.as_ref().is_some_and(|unpacked| !unpacked.whole);

    let media = header(head, "content-type").unwrap_or_default().to_ascii_lowercase();
    let shown = String::from_utf8_lossy(plain);
    if !is_text(plain, &shown, &media) {
        text.kind = BodyKind::Binary;
        return text;
    }
    let start = shown.trim_start();
    let opens = start.starts_with(['{', '[']);
    // Checks the form only, so numbers aren't read.
    let is_json = (opens || media.contains("json"))
        && serde_json::from_str::<IgnoredAny>(&shown).is_ok();
    let looks_like_html = |tag: &str| {
        start.get(..tag.len()).is_some_and(|beginning| beginning.eq_ignore_ascii_case(tag))
    };
    text.kind = if is_json || media.contains("json") {
        BodyKind::Json
    } else if media.contains("html")
        || looks_like_html("<!doctype html")
        || looks_like_html("<html")
    {
        BodyKind::Html
    } else {
        BodyKind::Text
    };
    let cut_json = text.kind == BodyKind::Json && text.shortened && opens;
    text.readable = (is_json || cut_json)
        .then(|| indented(&shown))
        .flatten()
        .unwrap_or_else(|| shown.to_string());
    text.body = String::from_utf8_lossy(&body.bytes).into_owned();
    text
}

fn is_text(bytes: &[u8], shown: &str, media: &str) -> bool {
    if bytes.contains(&0) {
        return false;
    }
    if media.starts_with("text/") {
        return true;
    }
    let mut all = 0;
    let mut odd = 0;
    for c in shown.chars() {
        all += 1;
        let usual = matches!(c, '\t' | '\n' | '\r' | '\u{c}' | '\u{1b}');
        if c == char::REPLACEMENT_CHARACTER || (c.is_control() && !usual) {
            odd += 1;
        }
    }
    // Text in an older encoding has some of these, a picture is full of them.
    odd * 10 <= all
}

/// Only changes the space between the parts, so numbers, their order and repeated names stay as
/// they were sent. `None` when it gets too long.
fn indented(json: &str) -> Option<String> {
    let is_space = |c: &char| matches!(c, ' ' | '\t' | '\n' | '\r');
    let mut out = String::with_capacity(json.len() + json.len() / 2);
    let mut depth = 0usize;
    let mut in_string = false;
    let mut chars = json.chars().peekable();
    let new_line = |out: &mut String, depth: usize| {
        out.push('\n');
        out.extend(std::iter::repeat_n("  ", depth));
    };
    while let Some(c) = chars.next() {
        if out.len() + 2 * depth > INDENTED {
            return None;
        }
        if in_string {
            out.push(c);
            match c {
                '\\' => out.extend(chars.next()),
                '"' => in_string = false,
                _ => {}
            }
            continue;
        }
        match c {
            c if is_space(&c) => {}
            '{' | '[' => {
                out.push(c);
                while chars.next_if(is_space).is_some() {}
                let close = if c == '{' { '}' } else { ']' };
                if chars.next_if_eq(&close).is_some() {
                    out.push(close);
                } else {
                    depth += 1;
                    new_line(&mut out, depth);
                }
            }
            '}' | ']' => {
                depth = depth.saturating_sub(1);
                new_line(&mut out, depth);
                out.push(c);
            }
            ',' => {
                out.push(c);
                new_line(&mut out, depth);
            }
            ':' => out.push_str(": "),
            _ => {
                in_string = c == '"';
                out.push(c);
            }
        }
    }
    Some(out)
}

pub struct Compared {
    pub lines: Vec<ComparedLine>,
    pub same: bool,
    pub only_sizes: bool,
}

/// Compares two answers, each with its head and its body. A body that wasn't kept, or not whole,
/// is never called the same as another one.
pub fn compare(left: (&[u8], &Captured), right: (&[u8], &Captured)) -> Compared {
    let whole = |body: &Captured| body.bytes.len() as u64 >= body.size;
    let both_whole = whole(left.1) && whole(right.1);
    let (left_text, right_text) = (text_of(left.0, left.1), text_of(right.0, right.1));
    let (left_head, right_head) = (head_lines(&left_text), head_lines(&right_text));

    if !is_comparable(&left_text, left.1) || !is_comparable(&right_text, right.1) {
        return Compared {
            lines: Vec::new(),
            same: both_whole && left_head == right_head && left.1.bytes == right.1.bytes,
            only_sizes: true,
        };
    }

    let until = Instant::now() + PATIENCE;
    let mut lines = Vec::new();
    compare_lines(&left_head, &right_head, until, &mut lines);
    let (left_body, right_body) = (body_lines(&left_text), body_lines(&right_text));
    if !left_body.is_empty() || !right_body.is_empty() {
        let empty = || Some(vec![part("", false)]);
        lines.push(ComparedLine { left: empty(), right: empty() });
    }
    compare_lines(&left_body, &right_body, until, &mut lines);
    let same = both_whole && left_head == right_head && left_text.readable == right_text.readable;
    Compared { lines, same, only_sizes: false }
}

fn is_comparable(text: &HttpText, body: &Captured) -> bool {
    let kept = body.size == 0 || !body.bytes.is_empty();
    kept && text.kind != BodyKind::Binary
        && text.readable.len() <= COMPARED
        && text.readable.split('\n').count() <= COMPARED_LINES
}

/// Without `Date`, which differs in every answer.
fn head_lines(text: &HttpText) -> Vec<&str> {
    let is_date = |line: &&str| {
        line.split_once(':').is_some_and(|(name, _)| name.trim().eq_ignore_ascii_case("date"))
    };
    text.head.split('\n').filter(|line| !line.is_empty() && !is_date(line)).collect()
}

fn body_lines(text: &HttpText) -> Vec<&str> {
    if text.readable.is_empty() {
        return Vec::new();
    }
    text.readable.split('\n').collect()
}

fn compare_lines(left: &[&str], right: &[&str], until: Instant, lines: &mut Vec<ComparedLine>) {
    for op in capture_diff_slices_deadline(Algorithm::Myers, left, right, Some(until)) {
        let same = matches!(op, DiffOp::Equal { .. });
        let (_, on_left, on_right) = op.as_tag_tuple();
        for at in 0..on_left.len().max(on_right.len()) {
            // Lines that were replaced stand next to each other, in order.
            let line = match (left[on_left.clone()].get(at), right[on_right.clone()].get(at)) {
                (Some(left), Some(right)) if same => ComparedLine {
                    left: Some(vec![part(left, false)]),
                    right: Some(vec![part(right, false)]),
                },
                (Some(left), Some(right)) => {
                    let (left, right) = compare_parts(left, right, until);
                    ComparedLine { left: Some(left), right: Some(right) }
                }
                (left, right) => ComparedLine {
                    left: left.map(|line| vec![part(line, true)]),
                    right: right.map(|line| vec![part(line, true)]),
                },
            };
            lines.push(line);
        }
    }
}

fn compare_parts(
    left: &str,
    right: &str,
    until: Instant,
) -> (Vec<ComparedPart>, Vec<ComparedPart>) {
    if left.len() > COMPARED_LINE || right.len() > COMPARED_LINE {
        return (vec![part(left, true)], vec![part(right, true)]);
    }
    let (left, right) = (words(left), words(right));
    let (mut left_parts, mut right_parts) = (Vec::new(), Vec::new());
    for op in capture_diff_slices_deadline(Algorithm::Myers, &left, &right, Some(until)) {
        let differs = !matches!(op, DiffOp::Equal { .. });
        let (_, on_left, on_right) = op.as_tag_tuple();
        add(&mut left_parts, &left[on_left], differs);
        add(&mut right_parts, &right[on_right], differs);
    }
    (left_parts, right_parts)
}

/// Whole words and numbers, and every other character by itself.
fn words(line: &str) -> Vec<&str> {
    let mut words = Vec::new();
    let mut start = 0;
    for (at, c) in line.char_indices() {
        if c.is_alphanumeric() {
            continue;
        }
        if start < at {
            words.push(&line[start..at]);
        }
        start = at + c.len_utf8();
        words.push(&line[at..start]);
    }
    if start < line.len() {
        words.push(&line[start..]);
    }
    words
}

fn add(parts: &mut Vec<ComparedPart>, words: &[&str], differs: bool) {
    if !words.is_empty() {
        parts.push(part(&words.concat(), differs));
    }
}

fn part(text: &str, differs: bool) -> ComparedPart {
    ComparedPart { text: text.to_string(), differs }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn gzip(bytes: &[u8]) -> Vec<u8> {
        let mut packed = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        packed.write_all(bytes).unwrap();
        packed.finish().unwrap()
    }

    #[test]
    fn json_keeps_its_numbers_and_order() {
        let body = br#"{"z":12345678901234567890123,"a":[1.10,{}],"z":"a,\"{b"}"#;
        let head = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n";
        let text = text_of(head, &Captured::whole(body.to_vec()));
        assert_eq!(text.kind, BodyKind::Json);
        assert_eq!(
            text.readable,
            "{\n  \"z\": 12345678901234567890123,\n  \"a\": [\n    1.10,\n    {}\n  ],\n  \
             \"z\": \"a,\\\"{b\"\n}"
        );
        // Endless nesting must not blow up either.
        assert!(indented(&"[".repeat(1_000_000)).is_none());
    }

    #[test]
    fn chunks_are_joined_and_bombs_stop_at_the_limit() {
        let head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n";
        let raw = b"3;x=y\r\nabc\r\n2\r\nde\r\n0\r\n\r\n";
        let joined = without_chunks(head, Captured::whole(raw.to_vec()));
        assert_eq!((joined.bytes.as_slice(), joined.size), (b"abcde".as_slice(), 5));
        let cut = without_chunks(head, Captured { bytes: raw[..14].to_vec(), size: 900 });
        assert_eq!((cut.bytes.as_slice(), cut.size), (b"abc".as_slice(), 900));
        let odd = without_chunks(head, Captured::whole(b"no chunks".to_vec()));
        assert_eq!(odd.bytes, b"no chunks");

        let head = b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n";
        let bomb = gzip(&vec![b'a'; UNPACKED + 1]);
        let text = text_of(head, &Captured::whole(bomb));
        assert_eq!(text.readable.len(), UNPACKED);
        assert!(text.shortened);
    }

    #[test]
    fn comparing_marks_only_what_differs() {
        let head = |date: &str| format!("HTTP/1.1 200 OK\r\nDate: {date}\r\n\r\n").into_bytes();
        let (first, second) = (head("Monday"), head("Tuesday"));
        let one = Captured::whole(br#"{"id":103,"name":"A"}"#.to_vec());
        let other = Captured::whole(br#"{"id":104,"name":"A"}"#.to_vec());

        assert!(compare((&first, &one), (&second, &one)).same);
        let compared = compare((&first, &one), (&second, &other));
        assert!(!compared.same && !compared.only_sizes);
        let marked: Vec<&str> = compared
            .lines
            .iter()
            .flat_map(|line| [&line.left, &line.right])
            .flatten()
            .flatten()
            .filter(|part| part.differs)
            .map(|part| part.text.as_str())
            .collect();
        assert_eq!(marked, ["103", "104"]);

        // Not kept, so nobody can say.
        let gone = Captured { bytes: Vec::new(), size: 21 };
        let compared = compare((&first, &gone), (&second, &gone));
        assert!(!compared.same && compared.only_sizes);
    }
}
