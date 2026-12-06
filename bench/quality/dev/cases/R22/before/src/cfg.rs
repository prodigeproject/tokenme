pub fn port(raw: &str, msg: &str) -> u16 {
    if raw.is_empty() {
        panic!(msg);
    }
    raw.parse().unwrap()
}
