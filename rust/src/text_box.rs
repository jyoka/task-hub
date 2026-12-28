//! The reader's comment box: a few rows of text to write in, wrapped by character, in a frame with round corners.
//! It holds what was typed and where the next character goes, and knows nothing of cards or actions (tui.rs does).
//!
//! The terminal's own cursor is put where the next character goes (TextBox::draw returns the place): an input method
//! shows the text it is still converting, and its candidates, there.

use ratatui::crossterm::event::KeyCode;
use ratatui::layout::{Position, Rect};
use ratatui::style::{Color, Style, Stylize};
use ratatui::text::{Line, Text};
use ratatui::widgets::{Block, BorderType, Clear, Paragraph};
use ratatui::Frame;
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

/// How a tab is drawn: the terminal would move its cursor instead.
const TAB: &str = "    ";
/// The frame's edges with a space inside each, and the column kept free for the cursor after a full row.
const SIDES: u16 = 5;

#[derive(Default)]
pub struct TextBox {
    text: String,
    at: usize,           // where the next character goes, in bytes
    goal: Option<usize>, // the column ↑ and ↓ keep to, over rows that are shorter
    top: usize,          // the first row on screen
    width: usize,        // the columns of text at the last draw: ↑ and ↓ move by the rows it made
}

fn shown(grapheme: &str) -> &str {
    if grapheme == "\t" { TAB } else { grapheme }
}

fn cols(text: &str) -> usize {
    text.graphemes(true).map(|g| shown(g).width()).sum()
}

impl TextBox {
    pub fn text(&self) -> &str {
        &self.text
    }

    /// Nothing to send: `task` takes no comment of spaces and empty lines.
    pub fn is_blank(&self) -> bool {
        self.text.trim().is_empty()
    }

    /// Puts text in where the cursor is, a typed character or a paste. Every line break becomes "\n"; the other
    /// control characters, but for the tab, are left out: they are no text, and a terminal would obey them.
    pub fn insert(&mut self, text: &str) {
        let clean: String = text.replace("\r\n", "\n").replace('\r', "\n").chars()
            .filter(|c| matches!(c, '\n' | '\t') || !c.is_control()).collect();
        self.text.insert_str(self.at, &clean);
        self.at += clean.len();
        self.goal = None;
    }

    pub fn key(&mut self, code: KeyCode) {
        match code {
            KeyCode::Up => return self.vertical(false),
            KeyCode::Down => return self.vertical(true),
            KeyCode::Char(c) => self.insert(c.encode_utf8(&mut [0; 4])),
            KeyCode::Enter => self.insert("\n"),
            KeyCode::Tab => self.insert("\t"),
            KeyCode::Backspace => {
                let from = self.before();
                self.text.replace_range(from..self.at, "");
                self.at = from;
            }
            KeyCode::Delete => self.text.replace_range(self.at..self.after(), ""),
            KeyCode::Left => self.at = self.before(),
            KeyCode::Right => self.at = self.after(),
            // of the line as it was written, not of the row it wraps to
            KeyCode::Home => self.at = self.text[..self.at].rfind('\n').map_or(0, |i| i + 1),
            KeyCode::End => self.at = self.text[self.at..].find('\n').map_or(self.text.len(), |i| self.at + i),
            _ => return,
        }
        self.goal = None;
    }

    /// The start of the character (grapheme) before the cursor.
    fn before(&self) -> usize {
        self.text.grapheme_indices(true).map(|(i, _)| i).take_while(|i| *i < self.at).last().unwrap_or(0)
    }

    /// The end of the character after the cursor.
    fn after(&self) -> usize {
        self.text.grapheme_indices(true).map(|(i, g)| i + g.len()).find(|end| *end > self.at).unwrap_or(self.text.len())
    }

    /// The rows at this width, as the bytes of each, without the line breaks.
    fn rows(&self, width: usize) -> Vec<(usize, usize)> {
        let (mut rows, mut start, mut used) = (vec![], 0, 0);
        for (i, g) in self.text.grapheme_indices(true) {
            if g == "\n" {
                rows.push((start, i));
                (start, used) = (i + 1, 0);
                continue;
            }
            let w = shown(g).width();
            if used > 0 && used + w > width {
                rows.push((start, i));
                (start, used) = (i, 0);
            }
            used += w;
        }
        rows.push((start, self.text.len()));
        rows
    }

    /// The cursor's row and column. Between two rows of one line it is at the start of the second.
    fn place(&self, rows: &[(usize, usize)]) -> (usize, usize) {
        let row = rows.iter().rposition(|(start, _)| *start <= self.at).unwrap_or(0);
        (row, cols(&self.text[rows[row].0..self.at]))
    }

    /// One row up or down, in the same column or as near as the row allows.
    fn vertical(&mut self, down: bool) {
        let rows = self.rows(self.width.max(1));
        let (row, col) = self.place(&rows);
        let goal = self.goal.unwrap_or(col);
        self.goal = Some(goal);
        let to = if down { row + 1 } else { row.wrapping_sub(1) };
        let Some(&(start, end)) = rows.get(to) else { return };
        // the end of a row that its line goes on after is the next row's start: stop before its last character
        let goes_on = rows.get(to + 1).is_some_and(|next| next.0 == end);
        let (mut at, mut used) = (start, 0);
        for (i, g) in self.text[start..end].grapheme_indices(true) {
            used += shown(g).width();
            let next = start + i + g.len();
            if used > goal || (goes_on && next == end) {
                break;
            }
            at = next;
        }
        self.at = at;
    }

    /// The rows it takes on a screen this wide, its frame included: at least 3, at most `most`.
    pub fn height(&self, width: u16, most: u16) -> u16 {
        let rows = self.rows(width.saturating_sub(SIDES).max(1) as usize).len();
        (rows.min(u16::MAX as usize - 2) as u16 + 2).clamp(3, most.max(3))
    }

    /// Draws the box, with `hint` while it is empty, and returns where the terminal's cursor goes. Without the 3 rows
    /// for a frame it draws the text alone: what is typed stays in sight.
    pub fn draw(&mut self, f: &mut Frame, area: Rect, title: &str, hint: &str, writing: bool) -> Option<Position> {
        f.render_widget(Clear, area);
        let mut inner = Rect { width: area.width.saturating_sub(1), ..area };
        if area.height >= 3 {
            let style = if writing { Style::new().fg(Color::Cyan) } else { Style::new().dim() };
            f.render_widget(Block::bordered().border_type(BorderType::Rounded).border_style(style)
                .title(format!(" {title} ")), area);
            inner = Rect::new(area.x + 2, area.y + 1, area.width.saturating_sub(SIDES), area.height - 2);
        }
        if inner.is_empty() {
            return None;
        }
        self.width = inner.width as usize;
        let rows = self.rows(self.width);
        let (row, col) = self.place(&rows);
        let height = inner.height as usize;
        // no further than the cursor's row needs, and no empty rows under the text
        self.top = self.top.min(row).max((row + 1).saturating_sub(height)).min(rows.len().saturating_sub(height));
        let drawn = Rect { width: inner.width + 1, ..inner }; // a wide character may be wider than the text's columns
        if self.text.is_empty() {
            f.render_widget(Line::from(hint).dim(), drawn);
        } else {
            let lines: Vec<Line> = rows.iter().skip(self.top).take(height)
                .map(|(start, end)| Line::from(self.text[*start..*end].replace('\t', TAB))).collect();
            f.render_widget(Paragraph::new(Text::from(lines)), drawn);
        }
        let x = inner.x + col.min(self.width) as u16;
        writing.then(|| Position::new(x, inner.y + (row - self.top) as u16))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::backend::TestBackend;
    use ratatui::Terminal;

    fn typed(text: &str) -> TextBox {
        let mut b = TextBox::default();
        for c in text.chars() {
            b.key(if c == '\n' { KeyCode::Enter } else { KeyCode::Char(c) });
        }
        b
    }

    fn press(b: &mut TextBox, keys: &[KeyCode]) {
        keys.iter().for_each(|k| b.key(*k));
    }

    /// The box drawn in the whole of a small screen: its rows inside the frame, and the cursor's column and row there.
    fn draw(b: &mut TextBox, width: u16, height: u16) -> (Vec<String>, (u16, u16)) {
        let mut term = Terminal::new(TestBackend::new(width, height)).unwrap();
        let mut at = None;
        let buf = term.draw(|f| at = b.draw(f, f.area(), "Comment", "HINT", true)).unwrap().buffer.clone();
        let rows = (1..height - 1).map(|y| {
            let (mut row, mut x) = (String::new(), 2);
            while x < width - 2 {
                row.push_str(buf[(x, y)].symbol());
                x += buf[(x, y)].symbol().width().max(1) as u16;
            }
            row.trim_end().to_string()
        }).collect();
        let at = at.unwrap();
        (rows, (at.x - 2, at.y - 1))
    }

    #[test]
    fn the_cursor_is_after_the_text_and_a_wide_character_takes_two_columns() {
        let mut b = typed("abあい\n日本c");
        assert_eq!(draw(&mut b, 30, 5), (vec!["abあい".into(), "日本c".into(), "".into()], (5, 1)));
        press(&mut b, &[KeyCode::Left, KeyCode::Left]);
        assert_eq!(draw(&mut b, 30, 5).1, (2, 1));
        press(&mut b, &[KeyCode::Home, KeyCode::Left]); // over the line break
        assert_eq!(draw(&mut b, 30, 5).1, (6, 0));
        press(&mut b, &[KeyCode::Home, KeyCode::Right, KeyCode::Right, KeyCode::Right]);
        assert_eq!(draw(&mut b, 30, 5).1, (4, 0));
        b.key(KeyCode::Char('x'));
        assert_eq!(b.text(), "abあxい\n日本c");
        press(&mut b, &[KeyCode::End, KeyCode::Char('.')]);
        assert_eq!(b.text(), "abあxい.\n日本c");
    }

    #[test]
    fn a_long_line_wraps_at_the_boxs_width_and_the_cursor_goes_with_it() {
        // 15 columns: 10 of text. Five wide characters fill a row; a sixth does not fit after "a" and four
        let mut b = typed("あいうえお");
        assert_eq!(draw(&mut b, 15, 5), (vec!["あいうえお".into(), "".into(), "".into()], (10, 0)));
        b.key(KeyCode::Char('か'));
        assert_eq!(draw(&mut b, 15, 5), (vec!["あいうえお".into(), "か".into(), "".into()], (2, 1)));
        b.key(KeyCode::Left);
        assert_eq!(draw(&mut b, 15, 5).1, (0, 1));
        let mut b = typed("aあいうえお");
        assert_eq!(draw(&mut b, 15, 5).0[..2], ["aあいうえ", "お"]);
        // the text is what was written: a wrap adds no line break
        assert_eq!(b.text(), "aあいうえお");
    }

    #[test]
    fn up_and_down_move_by_rows_and_keep_the_column() {
        let mut b = typed("0123456789abcdef\nあ\nあいうえ");
        draw(&mut b, 15, 8); // rows: 0123456789 / abcdef / あ / あいうえ
        let mut at = |keys: &[KeyCode]| {
            press(&mut b, keys);
            draw(&mut b, 15, 8).1
        };
        assert_eq!(at(&[]), (8, 3));
        assert_eq!(at(&[KeyCode::Up]), (2, 2)); // as near as the row allows
        assert_eq!(at(&[KeyCode::Up]), (6, 1));
        assert_eq!(at(&[KeyCode::Up]), (8, 0)); // and back to the column it came from
        assert_eq!(at(&[KeyCode::Up]), (8, 0)); // nothing above
        assert_eq!(at(&[KeyCode::Down, KeyCode::Down, KeyCode::Down]), (8, 3));
        assert_eq!(at(&[KeyCode::Down]), (8, 3));
        // an odd column inside a wide character goes to its start
        assert_eq!(at(&[KeyCode::Up, KeyCode::Up, KeyCode::Home, KeyCode::Right, KeyCode::Down]), (1, 1));
        assert_eq!(at(&[KeyCode::Down]), (0, 2));
        // the end of a full row belongs to the next one: ↑ stays on the row it goes to
        let mut b = typed("0123456789abcdefghij");
        draw(&mut b, 15, 8);
        press(&mut b, &[KeyCode::Up]);
        assert_eq!(draw(&mut b, 15, 8).1, (9, 0));
    }

    #[test]
    fn backspace_and_delete_take_one_character_as_a_person_sees_it() {
        let mut b = typed("a👩‍👩‍👧が🇯🇵"); // a family of 3 joined, a combining mark, a flag of 2 letters
        b.insert("か\u{3099}");
        for left in ["a👩‍👩‍👧が🇯🇵", "a👩‍👩‍👧が", "a👩‍👩‍👧", "a", "", ""] {
            b.key(KeyCode::Backspace);
            assert_eq!(b.text(), left);
        }
        let mut b = typed("👩‍👩‍👧b\nc");
        press(&mut b, &[KeyCode::Up, KeyCode::Home, KeyCode::Delete]);
        assert_eq!(b.text(), "b\nc");
        press(&mut b, &[KeyCode::End, KeyCode::Delete, KeyCode::Delete, KeyCode::Delete]);
        assert_eq!(b.text(), "b");
    }

    #[test]
    fn a_paste_goes_in_at_the_cursor_with_its_lines_and_without_control_characters() {
        let mut b = typed("前後");
        b.key(KeyCode::Left);
        b.insert("一\r\n二\r三\n\n\ty\x1b[31m\x07");
        assert_eq!(b.text(), "前一\n二\n三\n\n\ty[31m後");
        let (rows, at) = draw(&mut b, 30, 8);
        assert_eq!(rows[..5], ["前一", "二", "三", "", "    y[31m後"]);
        assert_eq!(at, (9, 4));
    }

    #[test]
    fn it_grows_with_the_text_to_its_limit_then_scrolls_to_the_cursor() {
        let mut b = typed("");
        assert_eq!(b.height(40, 8), 3);
        assert_eq!(draw(&mut b, 40, 3), (vec!["HINT".into()], (0, 0)));
        assert!(b.is_blank() && typed(" \n　\n").is_blank());
        b.insert("1\n2\n3\n4");
        assert_eq!(b.height(40, 8), 6);
        b.insert("\n5\n6\n7\n8");
        assert_eq!(b.height(40, 8), 8);
        assert_eq!(b.height(40, 1), 3);
        assert_eq!(draw(&mut b, 40, 5), (vec!["6".into(), "7".into(), "8".into()], (1, 2)));
        press(&mut b, &[KeyCode::Up; 5]);
        assert_eq!(draw(&mut b, 40, 5), (vec!["3".into(), "4".into(), "5".into()], (1, 0)));
    }

    #[test]
    fn no_size_of_the_screen_makes_it_panic() {
        for width in 1..9 {
            for height in 1..6 {
                let mut b = typed("日本語\tabc\n👩‍👩‍👧");
                let mut term = Terminal::new(TestBackend::new(width, height)).unwrap();
                for key in [KeyCode::Up, KeyCode::Up, KeyCode::Down, KeyCode::End, KeyCode::Backspace] {
                    term.draw(|f| {
                        if let Some(at) = b.draw(f, f.area(), "Comment", "HINT", true) {
                            assert!(f.area().contains(at), "{at:?} in {width}x{height}");
                        }
                    }).unwrap();
                    b.key(key);
                }
            }
        }
    }
}
