//! Endpoint identity and generations (platform-independent part).
//!
//! A [`StreamKey`](crate::StreamKey) binds the host nonce, the input and
//! output endpoint *generations* and the capture epoch. A generation is a
//! counter the device layer bumps whenever the default route, the device
//! state or the stream format changes; the raw endpoint identifier behind it
//! stays in memory and never reaches a log or an event. [`DeviceBinding`]
//! holds the identifier privately and exposes only a salted, process-local
//! label; its `Debug`/`Display` print that label.
//!
//! The Windows implementation (WASAPI notifications, cpal streams, the DSP
//! worker) lives in [`win`] behind the `wasapi` feature.

/// Which endpoint a generation refers to.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Endpoint {
    Input,
    Output,
}

impl Endpoint {
    pub fn as_str(&self) -> &'static str {
        match self {
            Endpoint::Input => "input",
            Endpoint::Output => "output",
        }
    }
}

/// Current generations of both endpoints.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct EndpointEpochs {
    pub input: u64,
    output: u64,
}

impl EndpointEpochs {
    pub fn new(input: u64, output: u64) -> Self {
        EndpointEpochs { input, output }
    }

    pub fn get(&self, which: Endpoint) -> u64 {
        match which {
            Endpoint::Input => self.input,
            Endpoint::Output => self.output,
        }
    }
}

/// Salted, process-local label for a raw identifier (never the raw value).
pub fn opaque_label(kind: &str, raw: &str) -> String {
    use std::hash::{BuildHasher, RandomState};
    static SALT: std::sync::OnceLock<RandomState> = std::sync::OnceLock::new();
    let hash = SALT.get_or_init(RandomState::new).hash_one(raw);
    format!("{kind}-{:08x}", (hash >> 16) as u32)
}

/// A raw endpoint identifier kept private. Not `Clone` on purpose, so the
/// identifier is not spread around by accident.
pub struct DeviceBinding {
    raw: String,
    label: String,
}

impl DeviceBinding {
    pub fn new(kind: &str, raw: String) -> Self {
        let label = opaque_label(kind, &raw);
        DeviceBinding { raw, label }
    }

    pub fn label(&self) -> &str {
        &self.label
    }

    /// Constant-time-ish comparison of two identifiers (lengths are public
    /// anyway; the salted label is what gets logged).
    pub fn matches(&self, other_raw: &str) -> bool {
        if self.raw.len() != other_raw.len() {
            return false;
        }
        let mut diff = 0u8;
        for (a, b) in self.raw.bytes().zip(other_raw.bytes()) {
            diff |= a ^ b;
        }
        diff == 0
    }
}

impl std::fmt::Debug for DeviceBinding {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.label)
    }
}

impl std::fmt::Display for DeviceBinding {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.label)
    }
}

/// Host authority check polled by the Windows worker. The mainline supplies
/// it from its own session state (`HostBridge.authorized(session)`); it must
/// return `true` only while the session that opened the backend is still the
/// current owner and no lock/revoke happened.
pub trait SessionGuard: Send {
    fn session_id(&self) -> &str;
    fn authorized(&self) -> bool;
}

/// One recorded change of an endpoint generation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EndpointChange {
    pub endpoint: Endpoint,
    pub epoch: u64,
    pub cause: &'static str,
}

/// Tracks both generations and queues changes for the DSP loop.
#[derive(Debug, Default)]
pub struct EpochTracker {
    epochs: EndpointEpochs,
    changes: std::collections::VecDeque<EndpointChange>,
}

impl EpochTracker {
    pub fn new() -> Self {
        EpochTracker::default()
    }

    pub fn epochs(&self) -> EndpointEpochs {
        self.epochs
    }

    /// Explicit binding (for tests and for a fresh enumeration).
    pub fn set(&mut self, epochs: EndpointEpochs) {
        self.epochs = epochs;
    }

    /// Bump one generation and record why. Returns the new value.
    pub fn bump(&mut self, which: Endpoint, cause: &'static str) -> u64 {
        match which {
            Endpoint::Input => {
                self.epochs.input = self.epochs.input.wrapping_add(1);
                self.changes.push_back(EndpointChange { endpoint: which, epoch: self.epochs.input, cause });
                self.epochs.input
            }
            Endpoint::Output => {
                self.epochs.output = self.epochs.output.wrapping_add(1);
                self.changes.push_back(EndpointChange { endpoint: which, epoch: self.epochs.output, cause });
                self.epochs.output
            }
        }
    }

    pub fn next_change(&mut self) -> Option<EndpointChange> {
        self.changes.pop_front()
    }

    pub fn pending_changes(&self) -> usize {
        self.changes.len()
    }
}

/// An owned device buffer as delivered by an audio callback. The callback
/// copies the interleaved samples into a `RawBlock` and pushes it into a
/// bounded queue; the DSP worker turns it into a [`RenderBlock`]/`InputBlock`].
///
/// [`RenderBlock`]: crate::RenderBlock
/// [`InputBlock`]: crate::InputBlock
#[derive(Debug, Clone, PartialEq)]
pub struct RawBlock {
    pub first_sample: u64,
    pub t_ns: u64,
    pub rate: u32,
    pub channels: u16,
    /// Interleaved samples.
    pub pcm: Vec<f32>,
    /// The producer knows this buffer is digital silence (host output idle).
    pub known_silence: bool,
}

impl RawBlock {
    pub fn frames(&self) -> u32 {
        if self.channels == 0 {
            0
        } else {
            (self.pcm.len() / self.channels as usize) as u32
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_are_opaque_and_bindings_do_not_leak() {
        let a = DeviceBinding::new("mic", "{0.0.0.00000000}.{a1}".to_owned());
        let b = DeviceBinding::new("mic", "{0.0.0.00000000}.{a1}".to_owned());
        assert_eq!(a.label(), b.label(), "same identifier, same label within the process");
        assert!(a.matches("{0.0.0.00000000}.{a1}"));
        assert!(!a.matches("{0.0.0.00000000}.{a2}"));
        let shown = format!("{a:?} {a}");
        assert!(!shown.contains("{0.0.0"), "raw identifier never printed: {shown}");
        assert!(shown.starts_with("mic-") && shown.len() == 2 * "mic-xxxxxxxx".len() + 1);
        assert_ne!(opaque_label("spk", "x"), opaque_label("mic", "x"));
    }

    #[test]
    fn tracker_bumps_and_reports_in_order() {
        let mut t = EpochTracker::new();
        assert_eq!(t.epochs(), EndpointEpochs::default());
        assert_eq!(t.bump(Endpoint::Input, "default changed"), 1);
        assert_eq!(t.bump(Endpoint::Output, "state changed"), 1);
        assert_eq!(t.bump(Endpoint::Input, "format changed"), 2);
        assert_eq!(t.epochs(), EndpointEpochs::new(2, 1));
        assert_eq!(t.pending_changes(), 3);
        assert_eq!(t.next_change().unwrap().endpoint, Endpoint::Input);
        assert_eq!(t.next_change().unwrap().cause, "state changed");
        assert_eq!(t.next_change().unwrap().epoch, 2);
        assert_eq!(t.next_change(), None);
    }

    #[test]
    fn raw_block_frame_count() {
        let b = RawBlock { first_sample: 0, t_ns: 0, rate: 48_000, channels: 2, pcm: vec![0.0; 960], known_silence: false };
        assert_eq!(b.frames(), 480);
    }
}

#[cfg(feature = "wasapi")]
pub mod win;
