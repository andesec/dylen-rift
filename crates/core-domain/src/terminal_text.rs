/// What a terminal shows after these bytes, as plain text: without colors, and with progress lines
/// that were drawn over each other reduced to the last one.
pub fn terminal_text(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    let mut out = String::with_capacity(text.len());
    let mut line = String::new();
    let mut chars = text.chars().peekable();
    // A carriage return only clears the line once something is written over it.
    let mut returned = false;
    while let Some(c) = chars.next() {
        match c {
            '\u{1b}' => match chars.next() {
                Some('[') => {
                    // Ends with a letter or one of @[\]^_`{|}~.
                    while chars.next().is_some_and(|c| !('\u{40}'..='\u{7e}').contains(&c)) {}
                }
                Some(']') => loop {
                    match chars.next() {
                        None | Some('\u{7}') => break,
                        Some('\u{1b}') if chars.peek() == Some(&'\\') => {
                            chars.next();
                            break;
                        }
                        Some(_) => {}
                    }
                },
                _ => {}
            },
            '\r' => returned = true,
            '\n' => {
                out.push_str(line.trim_end());
                out.push('\n');
                line.clear();
                returned = false;
            }
            '\t' => line.push(c),
            c if c.is_control() => {}
            c => {
                if std::mem::take(&mut returned) {
                    line.clear();
                }
                line.push(c);
            }
        }
    }
    out.push_str(line.trim_end());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keeps_what_a_terminal_would_show() {
        let raw = b"\x1b[32mstart\x1b[0m\r\n:: 1/100 ::\r:: 100/100 ::\r\nadmin [200]\r\n\x1b]0;t\x07end";
        assert_eq!(terminal_text(raw), "start\n:: 100/100 ::\nadmin [200]\nend");
    }
}
