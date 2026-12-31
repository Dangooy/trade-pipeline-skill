// Standalone parity experiment. No file access, crates or application integration.
use std::io::{self, BufRead};

fn valid(length: usize, spans: &[(usize,usize)]) -> bool {
    let mut cursor = 0;
    for &(start,end) in spans {
        if start != cursor || start >= end || end > length {
            return false;
        }
        cursor = end;
    }
    cursor > 0 && cursor == length
}

fn parse(line: &str) -> Option<(usize, Vec<(usize,usize)>)> {
    let mut tokens = line.split_ascii_whitespace();
    let len = tokens.next()?.parse().ok()?;
    let mut pairs = vec![];
    while let Some(start) = tokens.next() {
        pairs.push((start.parse().ok()?,tokens.next()?.parse().ok()?));
    }
    Some((len,pairs))
}

fn main() {
    for line in io::stdin().lock().lines().map_while(Result::ok) {
        let accepted = parse(&line).is_some_and(|(length,spans)| valid(length,&spans));
        println!("{}",u8::from(accepted));
    }
}
