//! Compile-time invariants for the read-only GUI package.

// Check effective compiler cfg, not just Cargo's feature graph: inherited or
// configured Rust flags can inject a writer cfg without changing Cargo JSON.
#[cfg(all(
    feature = "packaged-gui-read-only",
    any(
        feature = "experimental-writes",
        feature = "experimental-display-writes",
        feature = "experimental-screenpad-brightness",
        feature = "packaged-display-writes"
    )
))]
compile_error!("packaged GUI must remain read-only; write and trial features are forbidden");
