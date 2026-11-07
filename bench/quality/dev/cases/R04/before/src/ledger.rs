pub fn apply(balance: i64, delta: i64) -> i64 {
    let next = balance + delta;
    if next < 0 {
        panic!("ledger would go negative: {}", next);
    }
    next
}
