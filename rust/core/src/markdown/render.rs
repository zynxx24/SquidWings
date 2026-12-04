//! markdown-it-py's `RendererHTML` with the commonmark preset's options (`xhtmlOut` on, no highlighter,
//! `language-` as the fence class prefix); `breaks` writes soft breaks as `<br />`.

use super::common::{escape_html, is_trim_char, md_trim, unescape_all};
use super::{Attr, Token};

fn attrs_html(attrs: &[(&str, Attr)]) -> String {
    let mut out = String::new();
    for (key, value) in attrs {
        out.push(' ');
        out.push_str(&escape_html(key));
        out.push_str("=\"");
        out.push_str(&escape_html(&value.text()));
        out.push('"');
    }
    out
}

/// `renderToken`, with the attributes given (the image rule sets its `alt` first).
fn render_token(tokens: &[Token], idx: usize, attrs: &[(&str, Attr)]) -> String {
    let token = &tokens[idx];
    if token.hidden {
        return String::new();
    }
    let mut out = String::new();
    if token.block && token.nesting != -1 && idx > 0 && tokens[idx - 1].hidden {
        out.push('\n');
    }
    out.push_str(if token.nesting == -1 { "</" } else { "<" });
    out.push_str(token.tag);
    out.push_str(&attrs_html(attrs));
    if token.nesting == 0 {
        out.push_str(" /");
    }
    let mut need_lf = token.block;
    if token.block && token.nesting == 1 && idx + 1 < tokens.len() {
        let next = &tokens[idx + 1];
        if next.kind == "inline" || next.hidden || (next.nesting == -1 && next.tag == token.tag) {
            need_lf = false;
        }
    }
    out.push_str(if need_lf { ">\n" } else { ">" });
    out
}

/// `renderInlineAsText`: what an image's `alt` says.
fn inline_as_text(tokens: &[Token]) -> String {
    let mut out = String::new();
    for token in tokens {
        match token.kind {
            "text" | "code_inline" | "html_inline" | "html_block" => out.push_str(&token.content),
            "image" => out.push_str(&inline_as_text(token.children.as_deref().unwrap_or(&[]))),
            "softbreak" | "hardbreak" => out.push('\n'),
            _ => {}
        }
    }
    out
}

fn fence(token: &Token) -> String {
    let info = if token.info.is_empty() { String::new() } else { md_trim(&unescape_all(&token.info)).to_string() };
    let highlighted = escape_html(&token.content);
    if info.is_empty() {
        return format!("<pre><code{}>{highlighted}</code></pre>\n", attrs_html(&token.attrs));
    }
    let lang = info.split(is_trim_char).next().unwrap_or("");
    let mut attrs = token.attrs.clone();
    let class = format!("language-{lang}");
    match attrs.iter_mut().find(|(k, _)| *k == "class") {
        Some(slot) => slot.1 = Attr::Text(format!("{} {class}", slot.1.text())),
        None => attrs.push(("class", Attr::Text(class))),
    }
    format!("<pre><code{}>{highlighted}</code></pre>\n", attrs_html(&attrs))
}

fn render_rule(tokens: &[Token], idx: usize, breaks: bool) -> String {
    let token = &tokens[idx];
    match token.kind {
        "code_inline" => format!("<code{}>{}</code>", attrs_html(&token.attrs), escape_html(&token.content)),
        "code_block" => {
            format!("<pre{}><code>{}</code></pre>\n", attrs_html(&token.attrs), escape_html(&token.content))
        }
        "fence" => fence(token),
        "image" => {
            let mut attrs = token.attrs.clone();
            let alt = inline_as_text(token.children.as_deref().unwrap_or(&[]));
            match attrs.iter_mut().find(|(k, _)| *k == "alt") {
                Some(slot) => slot.1 = Attr::Text(alt),
                None => attrs.push(("alt", Attr::Text(alt))),
            }
            render_token(tokens, idx, &attrs)
        }
        "hardbreak" => "<br />\n".into(),
        "softbreak" => (if breaks { "<br />\n" } else { "\n" }).into(),
        "text" => escape_html(&token.content),
        "html_block" | "html_inline" => token.content.clone(),
        _ => render_token(tokens, idx, &token.attrs),
    }
}

fn render_inline(tokens: &[Token], breaks: bool) -> String {
    (0..tokens.len()).map(|i| render_rule(tokens, i, breaks)).collect()
}

/// `RendererHTML.render(tokens)`.
pub fn render_html(tokens: &[Token], breaks: bool) -> String {
    let mut out = String::new();
    for (i, token) in tokens.iter().enumerate() {
        if token.kind == "inline" {
            if let Some(children) = token.children.as_deref() {
                out.push_str(&render_inline(children, breaks));
            }
        } else {
            out.push_str(&render_rule(tokens, i, breaks));
        }
    }
    out
}
