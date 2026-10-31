//! Pure, inert preflight for a possible persistent lower-display control.
//!
//! A candidate is not a write authorization. In particular, the caller-supplied
//! identity and layout evidence cannot prove an independent recovery owner.

use super::DisplayOutput;

/// Explicit desired state, rather than a blind inversion of the last reading.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum RequestedState {
    /// Request an enabled lower display.
    On,
    /// Request a disabled lower display.
    Off,
}

/// State reported by a supplied display inventory, not the result of a write.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ObservedState {
    /// The inventory reports the target enabled.
    On,
    /// The inventory reports the target disabled.
    Off,
}

/// Caller-supplied evidence from one inventory; this module does not acquire or authenticate it.
#[derive(Clone, Copy, Debug)]
pub struct Observation<'a> {
    /// All outputs in this inventory, including the primary output.
    pub outputs: &'a [DisplayOutput],
    /// Session identity supplied by the caller, not verified by this module.
    pub session: &'a str,
    /// Target identity supplied by the caller; a connector name alone is insufficient.
    pub target_identity: &'a str,
    /// Whether the caller reports the GUI is still available.
    pub gui_available: bool,
}

/// Why a candidate cannot be made from the supplied evidence.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Refusal {
    /// An observation has no session or target identity evidence.
    MissingIdentity,
    /// The supplied session differs between observations.
    SessionChanged,
    /// The supplied target identity differs, even if the connector name is reused.
    TargetReplaced,
    /// The GUI is no longer available; recovery must not depend on it.
    GuiUnavailable,
    /// Any output or layout field changed between observations.
    LayoutChanged,
    /// The target connector is absent.
    TargetMissing,
    /// Multiple outputs claim the same target connector.
    AmbiguousTarget,
    /// The target is reported disconnected.
    Disconnected,
    /// The target is primary, so it cannot be treated as the lower display.
    PrimaryTarget,
    /// Disabling this target would leave no other connected enabled output with a mode.
    LastEnabledOutput,
    /// The target lacks a current mode; no persistent restoration can be inferred.
    MissingMode,
    /// There is not exactly one connected enabled primary output with a mode.
    PrimaryUnavailable,
}

/// An inert suggestion; neither the requested nor proposed state is a confirmed new observation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Candidate {
    /// The state explicitly requested by the caller.
    pub requested: RequestedState,
    /// The state actually reported at preflight time.
    pub observed: ObservedState,
    /// Whether the reported state already agrees with the request.
    pub already_observed: bool,
}

/// Compare two caller-supplied observations and describe an explicit state request.
///
/// This never writes, arms a watchdog, proves physical identity, or establishes a
/// recovery path. A candidate must not be used as permission for a persistent write.
/// After any delay or GUI loss, the old evidence is stale; re-observe and recheck.
/// Even matching snapshots do not eliminate KScreen time-of-check/time-of-use races.
pub fn preflight(
    baseline: Observation<'_>,
    fresh: Observation<'_>,
    target_name: &str,
    requested: RequestedState,
) -> Result<Candidate, Refusal> {
    if baseline.session.is_empty()
        || baseline.target_identity.is_empty()
        || fresh.session.is_empty()
        || fresh.target_identity.is_empty()
    {
        return Err(Refusal::MissingIdentity);
    }
    if !fresh.gui_available || !baseline.gui_available {
        return Err(Refusal::GuiUnavailable);
    }
    if baseline.session != fresh.session {
        return Err(Refusal::SessionChanged);
    }
    if baseline.target_identity != fresh.target_identity {
        return Err(Refusal::TargetReplaced);
    }
    if baseline.outputs != fresh.outputs {
        return Err(Refusal::LayoutChanged);
    }
    let mut matches = fresh
        .outputs
        .iter()
        .filter(|output| output.name == target_name);
    let target = matches.next().ok_or(Refusal::TargetMissing)?;
    if matches.next().is_some() {
        return Err(Refusal::AmbiguousTarget);
    }
    if !target.connected {
        return Err(Refusal::Disconnected);
    }
    if target.primary {
        return Err(Refusal::PrimaryTarget);
    }
    if target.current_mode.is_none() {
        return Err(Refusal::MissingMode);
    }
    if requested == RequestedState::Off
        && target.enabled
        && !fresh.outputs.iter().any(|other| {
            other.name != target_name
                && other.connected
                && other.enabled
                && other.current_mode.is_some()
        })
    {
        return Err(Refusal::LastEnabledOutput);
    }
    if fresh
        .outputs
        .iter()
        .filter(|output| {
            output.primary && output.connected && output.enabled && output.current_mode.is_some()
        })
        .count()
        != 1
    {
        return Err(Refusal::PrimaryUnavailable);
    }
    let observed = if target.enabled {
        ObservedState::On
    } else {
        ObservedState::Off
    };
    Ok(Candidate {
        requested,
        observed,
        already_observed: matches!(
            (requested, observed),
            (RequestedState::On, ObservedState::On) | (RequestedState::Off, ObservedState::Off)
        ),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::display::{DisplayMode, DisplayPosition};

    fn output(name: &str, enabled: bool, primary: bool) -> DisplayOutput {
        DisplayOutput {
            name: name.into(),
            connected: true,
            enabled,
            primary,
            priority: if primary { 1 } else { 2 },
            scale: 1.0,
            rotation: 1,
            replication_source: 0,
            follow_preferred_mode: false,
            current_mode: Some(DisplayMode {
                id: format!("mode-{name}"),
                width: 1920,
                height: 1080,
                refresh_rate_hz: 60.0,
            }),
            position: DisplayPosition { x: 0, y: 0 },
        }
    }

    fn layout() -> Vec<DisplayOutput> {
        vec![output("eDP", true, true), output("lower", true, false)]
    }

    fn observation<'a>(outputs: &'a [DisplayOutput]) -> Observation<'a> {
        Observation {
            outputs,
            session: "session-1",
            target_identity: "owner-mapped-target-1",
            gui_available: true,
        }
    }

    #[test]
    fn explicit_requests_report_observed_state_without_pretending_to_apply() {
        let outputs = layout();
        let observed = observation(&outputs);
        assert_eq!(
            preflight(observed, observed, "lower", RequestedState::Off),
            Ok(Candidate {
                requested: RequestedState::Off,
                observed: ObservedState::On,
                already_observed: false,
            })
        );
        assert_eq!(
            preflight(observed, observed, "lower", RequestedState::On),
            Ok(Candidate {
                requested: RequestedState::On,
                observed: ObservedState::On,
                already_observed: true,
            })
        );
        let mut disabled = layout();
        disabled[1].enabled = false;
        assert_eq!(
            preflight(
                observation(&disabled),
                observation(&disabled),
                "lower",
                RequestedState::On
            )
            .map(|candidate| candidate.observed),
            Ok(ObservedState::Off)
        );
    }

    #[test]
    fn refuses_layout_drift_even_on_an_unrelated_output() {
        let before = layout();
        let mut after = before.clone();
        after[0].position.x = 12;
        assert_eq!(
            preflight(
                observation(&before),
                observation(&after),
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::LayoutChanged)
        );
    }

    #[test]
    fn refuses_replacement_even_when_connector_and_layout_match() {
        let outputs = layout();
        let before = observation(&outputs);
        let after = Observation {
            target_identity: "replacement",
            ..before
        };
        assert_eq!(
            preflight(before, after, "lower", RequestedState::Off),
            Err(Refusal::TargetReplaced)
        );
    }

    #[test]
    fn refuses_gui_loss_and_session_change() {
        let outputs = layout();
        let before = observation(&outputs);
        assert_eq!(
            preflight(
                before,
                Observation {
                    gui_available: false,
                    ..before
                },
                "lower",
                RequestedState::On
            ),
            Err(Refusal::GuiUnavailable)
        );
        assert_eq!(
            preflight(
                before,
                Observation {
                    session: "new-session",
                    ..before
                },
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::SessionChanged)
        );
    }

    #[test]
    fn refuses_unsafe_or_ambiguous_targets() {
        let outputs = layout();
        let cases = [
            ("absent", RequestedState::Off, Refusal::TargetMissing),
            ("eDP", RequestedState::Off, Refusal::PrimaryTarget),
        ];
        for (name, request, reason) in cases {
            assert_eq!(
                preflight(observation(&outputs), observation(&outputs), name, request),
                Err(reason)
            );
        }
        let mut ambiguous = outputs.clone();
        ambiguous.push(output("lower", true, false));
        assert_eq!(
            preflight(
                observation(&ambiguous),
                observation(&ambiguous),
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::AmbiguousTarget)
        );
        let mut disconnected = outputs.clone();
        disconnected[1].connected = false;
        assert_eq!(
            preflight(
                observation(&disconnected),
                observation(&disconnected),
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::Disconnected)
        );
        let mut only = outputs.clone();
        only[0].enabled = false;
        assert_eq!(
            preflight(
                observation(&only),
                observation(&only),
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::LastEnabledOutput)
        );
        let mut no_primary = outputs.clone();
        no_primary[0].enabled = false;
        no_primary.push(output("external", true, false));
        assert_eq!(
            preflight(
                observation(&no_primary),
                observation(&no_primary),
                "lower",
                RequestedState::Off
            ),
            Err(Refusal::PrimaryUnavailable)
        );
        let mut no_mode = outputs.clone();
        no_mode[1].current_mode = None;
        assert_eq!(
            preflight(
                observation(&no_mode),
                observation(&no_mode),
                "lower",
                RequestedState::On
            ),
            Err(Refusal::MissingMode)
        );
    }
}
