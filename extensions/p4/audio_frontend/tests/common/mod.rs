//! Shared test harness: a real [`Frontend`] on a virtual clock with exact
//! 48 kHz device timelines (10 ms buffers), so every test is deterministic.
#![allow(dead_code)]

use std::sync::{Arc, Mutex};

use audio_frontend as af;
use af::{Fault, Frame, InputBlock, Revoke, RenderBlock, RenderState, StreamKey};

pub const RATE: u32 = 48_000;
pub const BLOCK: usize = 480; // 10 ms
pub const MS: u64 = 1_000_000;
pub const T0: u64 = 1_000_000_000;

#[derive(Default)]
pub struct Collector {
    pub frames: Vec<Frame>,
    pub revokes: Vec<Revoke>,
}

struct Shared(Arc<Mutex<Collector>>);

impl af::Sink for Shared {
    fn frame(&mut self, frame: Frame) -> Result<(), Fault> {
        self.0.lock().unwrap().frames.push(frame);
        Ok(())
    }

    fn revoke(&mut self, revoke: Revoke) {
        self.0.lock().unwrap().revokes.push(revoke);
    }
}

pub struct Harness {
    pub frontend: af::Frontend,
    pub collector: Arc<Mutex<Collector>>,
    /// Virtual monotonic "now" of the device side (absolute, includes T0).
    pub now: u64,
    pub in_pos: u64,
    pub out_pos: u64,
}

impl Harness {
    pub fn new(config: af::Config) -> Self {
        let collector = Arc::new(Mutex::new(Collector::default()));
        let frontend = af::Frontend::open_with_clock(config, Box::new(Shared(collector.clone())), Box::new(af::clock::VirtualClock::new(T0)))
            .expect("config");
        Harness { frontend, collector, now: T0, in_pos: 0, out_pos: 0 }
    }

    pub fn default_config() -> af::Config {
        af::Config { device_in_rate: RATE, device_out_rate: RATE, proc_rate: RATE, ..af::Config::default() }
    }

    pub fn start(&mut self, epoch: u64) -> StreamKey {
        self.frontend.start(&[0x11; 32], epoch).expect("start")
    }

    pub fn frames(&self) -> Vec<Frame> {
        self.collector.lock().unwrap().frames.clone()
    }

    pub fn revokes(&self) -> Vec<Revoke> {
        self.collector.lock().unwrap().revokes.clone()
    }

    pub fn ns(samples: u64) -> u64 {
        samples * 1_000_000_000 / RATE as u64
    }

    /// Feed one render buffer (speaker) of `frames` mono samples at the
    /// current output cursor. Returns the frontend result.
    pub fn render(&mut self, pcm: &[f32], state: RenderState) -> Result<(), Fault> {
        let t = T0 + Self::ns(self.out_pos);
        let block = RenderBlock { device_epoch: self.frontend.config().output_epoch, first_sample: self.out_pos, t_ns: t, rate: RATE, channels: 1, state, pcm };
        let r = self.frontend.render(block);
        self.out_pos += (pcm.len() / 1) as u64;
        self.now = self.now.max(T0 + Self::ns(self.out_pos));
        r
    }

    pub fn render_silence(&mut self, frames: usize) -> Result<(), Fault> {
        self.render(&vec![0.0; frames], RenderState::KnownSilence)
    }

    /// Feed one capture buffer (microphone) of `frames` mono samples at the
    /// current input cursor.
    pub fn capture(&mut self, pcm: &[f32]) -> Result<(), Fault> {
        let t = T0 + Self::ns(self.in_pos);
        let block = InputBlock { device_epoch: self.frontend.config().input_epoch, first_sample: self.in_pos, t_ns: t, rate: RATE, channels: 1, pcm };
        let r = self.frontend.capture(block);
        self.in_pos += pcm.len() as u64;
        self.now = self.now.max(T0 + Self::ns(self.in_pos));
        r
    }

    /// One 10 ms step: speaker silent, microphone `capture`.
    pub fn step(&mut self, capture: &[f32]) -> (Result<(), Fault>, Result<(), Fault>) {
        let r = self.render_silence(BLOCK);
        let c = self.capture(capture);
        (r, c)
    }

    /// Run `blocks` steps of silence on both paths.
    pub fn idle(&mut self, blocks: usize) {
        for _ in 0..blocks {
            let _ = self.step(&vec![0.0; BLOCK]);
        }
    }

    /// Run `blocks` steps with the given closure generating each 10 ms
    /// capture buffer from its absolute position.
    pub fn run<F: FnMut(u64, &mut [f32])>(&mut self, blocks: usize, mut gen: F) {
        let mut buf = vec![0.0f32; BLOCK];
        for _ in 0..blocks {
            let pos = self.in_pos;
            buf.fill(0.0);
            gen(pos, &mut buf);
            let _ = self.step(&buf);
        }
    }
}

pub fn rms(samples: &[f32]) -> f32 {
    if samples.is_empty() {
        return 0.0;
    }
    (samples.iter().map(|v| v * v).sum::<f32>() / samples.len() as f32).sqrt()
}

pub fn frame_rms(frame: &Frame) -> f32 {
    rms(&frame.pcm.iter().map(|v| *v as f32 / 32767.0).collect::<Vec<_>>())
}

/// Deterministic noise, position-addressable.
pub fn noise(seed: u64, index: u64) -> f32 {
    let h = |i: u64| -> f32 {
        let mut x = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15).wrapping_add(i.wrapping_mul(0xbf58_476d_1ce4_e5b9));
        x ^= x >> 31;
        x = x.wrapping_mul(0x94d0_49bb_1331_11eb);
        x ^= x >> 29;
        (x >> 11) as f32 / (1u64 << 53) as f32 * 2.0 - 1.0
    };
    (h(index) + 0.7 * h(index.wrapping_sub(1)) + 0.4 * h(index.wrapping_sub(2))) / 1.27
}
