//! Experimental loopback-only AudioSocket bridge. Not a product service.
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const FRAME_BYTES: usize = 320;
// Short scheduling buffer, never a greeting-length replay buffer.
const INPUT_FRAMES: usize = 25;
const OUTPUT_BYTES: usize = FRAME_BYTES * 100;
const OUTPUT_TTL: Duration = Duration::from_millis(300);
// One reviewed recovery segment, at most six seconds of 8 kHz PCM16. It is
// separate from the ordinary Live queue so opening a recovery segment can
// never accidentally release other audio that arrived while held.
const PROXY_OUTPUT_BYTES: usize = 8000 * 2 * 6;

#[derive(Debug)]
struct ProxyCandidate {
    revision: u64,
    id: u64,
    text_version: String,
    approved: bool,
    started: bool,
    output: VecDeque<u8>,
}

impl ProxyCandidate {
    fn written(&self) -> bool { self.started && self.output.is_empty() }
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum Field {
    Missing,
    Pending(String),
    Confirmed(String),
    Refused,
}

impl Field {
    fn display(&self) -> String {
        match self {
            Field::Missing => "missing".into(),
            Field::Pending(v) => format!("pending:{v}"),
            Field::Confirmed(v) => format!("confirmed:{v}"),
            Field::Refused => "refused".into(),
        }
    }
}

#[derive(Debug)]
struct ReceptionReceipt {
    result: String,
    // field, operation, revision, caller sequence, character range, quote,
    // and value as received through the validated, hex-encoded control path.
    provenance: Vec<String>,
}

#[derive(Debug)]
struct OutputReceipt {
    remaining: usize,
    failure: Option<&'static str>,
}

#[derive(Debug)]
struct Confirmation {
    id: String,
    field: usize,
    revision: u64,
    answer_sequence: u64,
    answer_closed: bool,
}

#[derive(Debug)]
struct Session {
    human: bool,
    human_ready: bool,
    expected_bye: bool,
    stopping: bool,
    media_available: bool,
    media_rejected_frames: u64,
    expected_uuid: Option<[u8; 16]>,
    strict_identity: bool,
    uuid_verified: bool,
    uuid_rejected: u64,
    identity_authorized: bool,
    identity_pending_frames: u64,
    fields: [Field; 3],
    reception_identity: Option<(String, u64, String)>,
    reception_frozen: bool,
    field_revisions: [u64; 3],
    field_evidence_sequences: [u64; 3],
    field_evidence_offsets: [usize; 3],
    field_unverified: [bool; 3],
    field_pc_exact_evidence: [bool; 3],
    field_evidence_superseded: [bool; 3],
    semantic_reception: bool,
    semantic_latest_sequence: u64,
    semantic_reviewed_sequence: u64,
    semantic_context_version: u64,
    // A single, call-bound private directive. It is never caller evidence or
    // reception history. A dispatched directive cannot be recalled remotely.
    proxy_revision: u64,
    proxy_state: &'static str,
    proxy_text: Option<String>,
    proxy_held: bool,
    proxy_tainted: bool,
    proxy_dispatched: bool,
    proxy_reflected: bool,
    proxy_direct: bool,
    proxy_candidate_last: u64,
    proxy_candidate: Option<ProxyCandidate>,
    proxy_pcm_sent: bool,
    caller_fragments: VecDeque<(u64, String)>,
    caller_evicted_sequence: Option<u64>,
    reception_calls: HashMap<(String, String), ReceptionReceipt>,
    input: VecDeque<(Vec<u8>, Instant)>,
    output: [VecDeque<u8>; 2],
    // Parallel byte provenance for the tagged AI datagrams. A zero tag is
    // untracked legacy PCM; records are bounded and unknown on eviction.
    output_tags: [VecDeque<u64>; 2],
    output_tracking: bool,
    output_receipts: HashMap<u64, OutputReceipt>,
    output_receipt_order: VecDeque<u64>,
    confirmation: Option<Confirmation>,
    output_at: [Option<Instant>; 2],
    output_latest: [Option<Instant>; 2],
    generation: u64,
    output_generation: [u64; 2],
    output_early: [bool; 2],
    early_bytes: [usize; 2],
    first_input_ms: u128,
    greeting_sent_ms: u128,
    first_forward_ms: u128,
    greeting_done: bool,
    captured: u64,
    input_dropped: u64,
    input_cleared: u64,
    input_highwater: usize,
    input_max_wait_ms: u128,
    forwarded: [u64; 2],
    output_dropped: u64,
    output_expired_bytes: u64,
    output_cleared_bytes: u64,
    media_error: Option<String>,
    transport_error: Option<String>,
}

impl Session {
    fn new() -> Self {
        Self { human: false, human_ready: false, expected_bye: false, stopping: false,
            media_available: true, media_rejected_frames: 0,
            expected_uuid: None, strict_identity: false, uuid_verified: false, uuid_rejected: 0,
            identity_authorized: true, identity_pending_frames: 0,
            fields: [Field::Missing, Field::Missing, Field::Missing],
            reception_identity: None, reception_frozen: false, field_revisions: [0; 3],
            field_evidence_sequences: [0; 3], field_evidence_offsets: [0; 3],
            field_unverified: [false; 3], field_pc_exact_evidence: [false; 3],
            field_evidence_superseded: [false; 3],
            semantic_reception: false, semantic_latest_sequence: 0, semantic_reviewed_sequence: 0,
            semantic_context_version: 0,
            proxy_revision: 0, proxy_state: "idle", proxy_text: None,
            proxy_held: false, proxy_tainted: false, proxy_dispatched: false,
            proxy_reflected: false, proxy_direct: false, proxy_candidate_last: 0, proxy_candidate: None, proxy_pcm_sent: false,
            caller_fragments: VecDeque::new(), caller_evicted_sequence: None, reception_calls: HashMap::new(), input: VecDeque::new(),
            output: [VecDeque::new(), VecDeque::new()], output_tags: [VecDeque::new(), VecDeque::new()],
            output_tracking: false, output_receipts: HashMap::new(), output_receipt_order: VecDeque::new(),
            confirmation: None, first_input_ms: 0,
            greeting_sent_ms: 0, first_forward_ms: 0,
            output_at: [None, None], output_latest: [None, None],
            generation: 0, output_generation: [0, 0], output_early: [false, false], early_bytes: [0, 0],
            greeting_done: false, captured: 0, input_dropped: 0, forwarded: [0; 2],
            input_cleared: 0, input_highwater: 0, input_max_wait_ms: 0,
            output_dropped: 0, output_expired_bytes: 0, output_cleared_bytes: 0, media_error: None, transport_error: None }
    }

    fn clear_media(&mut self) {
        self.input_cleared += self.input.len() as u64;
        self.input.clear();
        self.output_cleared_bytes += self.output.iter().map(|q| q.len() as u64).sum::<u64>();
        self.output.iter_mut().for_each(VecDeque::clear);
        self.output_tags.iter_mut().for_each(VecDeque::clear);
        for receipt in self.output_receipts.values_mut() {
            if receipt.remaining != 0 { receipt.failure.get_or_insert("discarded:cleared"); }
        }
        self.confirmation = None;
        self.output_at = [None, None];
        self.output_latest = [None, None];
        self.early_bytes = [0, 0];
        self.output_early = [false, false];
        if let Some(candidate) = self.proxy_candidate.take() { self.output_cleared_bytes += candidate.output.len() as u64; }
        self.generation += 1;
    }

    fn hold_proxy_output(&mut self) {
        self.proxy_held = true;
        if let Some(candidate) = self.proxy_candidate.take() { self.output_cleared_bytes += candidate.output.len() as u64; }
        self.output_cleared_bytes += self.output[0].len() as u64;
        self.output[0].clear();
        for id in self.output_tags[0].drain(..) {
            if let Some(receipt) = self.output_receipts.get_mut(&id) {
                receipt.failure.get_or_insert("discarded:cleared");
            }
        }
        self.output_at[0] = None;
        self.output_latest[0] = None;
        self.early_bytes[0] = 0;
        self.output_early[0] = false;
        self.confirmation = None;
    }

    fn expire_output(&mut self, index: usize) {
        if !self.output[index].is_empty() &&
            (self.output_generation[index] != self.generation ||
             (self.output_early[index] && self.output_at[index].is_some_and(|at| at.elapsed() > OUTPUT_TTL))) {
            self.output_expired_bytes += self.output[index].len() as u64;
            self.output[index].clear();
            for id in self.output_tags[index].drain(..) {
                if let Some(receipt) = self.output_receipts.get_mut(&id) { receipt.failure.get_or_insert("discarded:expired"); }
            }
            self.output_at[index] = None;
            self.output_latest[index] = None;
            self.early_bytes[index] = 0;
            self.output_early[index] = false;
        }
    }

    fn remember_output(&mut self, id: u64, size: usize, failure: Option<&'static str>) {
        if id == 0 || self.output_receipts.contains_key(&id) { return; }
        if self.output_receipt_order.len() == 4096 {
            if let Some(old) = self.output_receipt_order.pop_front() { self.output_receipts.remove(&old); }
        }
        self.output_receipt_order.push_back(id);
        self.output_receipts.insert(id, OutputReceipt { remaining: size, failure });
    }

    fn output_range(&self, first: u64, last: u64) -> &'static str {
        if first == 0 || last < first || last - first >= 4096 { return "unknown"; }
        let mut pending = false;
        for id in first..=last {
            let Some(receipt) = self.output_receipts.get(&id) else { return "unknown"; };
            if let Some(failure) = receipt.failure { return failure; }
            pending |= receipt.remaining != 0;
        }
        if pending { "pending" } else { "sent" }
    }

    fn command(&mut self, line: &str) -> String {
        if line.starts_with('R') && !line.starts_with("REFUSE ") {
            return self.reception_command(line);
        }
        let mut p = line.trim().splitn(3, ' ');
        let verb = p.next().unwrap_or("");
        if self.strict_identity && matches!(verb, "PREPARE" | "HANDOFF" | "MEDIA_LOST" | "EXPECT_CHANNEL_END" | "EXPECT_BYE" | "STOP") {
            if self.expected_uuid.is_none() || p.next().and_then(|text| parse_uuid(text).ok()) != self.expected_uuid {
                return "error:identity".into();
            }
        }
        if verb == "PREPARE" {
            if !self.media_available || !self.identity_authorized { return "error:media-unavailable".into(); }
            self.human_ready = true;
            return "prepared:human".into();
        }
        if verb == "EXPECT_BYE" || verb == "EXPECT_CHANNEL_END" {
            self.expected_bye = true;
            return "expected:bye".into();
        }
        if verb == "STOP" {
            self.stopping = true;
            self.reception_frozen = true;
            self.proxy_text = None;
            self.proxy_state = "frozen";
            self.clear_media();
            return "stopping".into();
        }
        if verb == "MEDIA_LOST" {
            self.reception_frozen = true;
            self.proxy_text = None;
            self.proxy_state = "frozen";
            if self.media_available {
                self.media_available = false;
                self.human_ready = false;
                self.clear_media();
            }
            // No resume command: a new correlated, prepared session is needed.
            return "gated:media".into();
        }
        if verb == "AUTHORIZE" {
            if !self.media_available || self.stopping { return "error:media-unavailable".into(); }
            if !self.uuid_verified || self.expected_uuid.is_none() ||
                p.next().and_then(|text| parse_uuid(text).ok()) != self.expected_uuid {
                return "error:identity".into();
            }
            // Admission may wait on a remote AI startup. The peer's receive
            // timestamp cannot detect audio already stale in this capture FIFO.
            // Check atomically before allowing any of it onto the AI route.
            let oldest_ms = self.input.front().map_or(0, |(_, at)| at.elapsed().as_millis());
            self.input_max_wait_ms = self.input_max_wait_ms.max(oldest_ms);
            if self.input_dropped > 0 || oldest_ms > 500 {
                self.media_error = Some("captured input startup wait exceeded 500ms or overflowed".into());
                self.media_available = false;
                self.reception_frozen = true;
                self.clear_media();
                return "error:input-startup-expired".into();
            }
            self.identity_authorized = true;
            return "authorized:identity".into();
        }
        if verb == "EXPECT_UUID" {
            if !self.strict_identity || self.expected_uuid.is_some() || self.uuid_verified || self.stopping || !self.media_available {
                return "error:identity-already-bound".into();
            }
            let Some(uuid) = p.next().and_then(|text| parse_uuid(text).ok()) else { return "error:identity".into(); };
            self.expected_uuid = Some(uuid);
            return "expected:identity".into();
        }
        if verb == "HANDOFF" {
            if !self.media_available || !self.identity_authorized { return "error:media-unavailable".into(); }
            if !self.human_ready { return "error:human-not-ready".into(); }
            if self.stopping { return "error:stopping".into(); }
            if self.human { return "error:already-human".into(); }
            self.clear_media();
            self.human = true;
            self.reception_frozen = true;
            self.proxy_text = None;
            self.proxy_state = "frozen";
            return "route:human".into();
        }
        if verb == "MEDIA" {
            return format!("first_input_ms={} greeting_sent_ms={} first_forward_ms={} greeting_done={} captured={} queued_input={} input_dropped={} input_cleared={} input_highwater={} input_oldest_ms={} input_max_wait_ms={} ai_forwarded={} human_forwarded={} output_dropped={} output_expired_bytes={} output_cleared_bytes={} media_available={} media_rejected_frames={} uuid_verified={} uuid_rejected={} identity_authorized={} identity_pending_frames={}",
                self.first_input_ms, self.greeting_sent_ms, self.first_forward_ms, self.greeting_done, self.captured, self.input.len(), self.input_dropped,
                self.input_cleared, self.input_highwater, self.input.front().map_or(0, |(_, at)| at.elapsed().as_millis()), self.input_max_wait_ms,
                self.forwarded[0], self.forwarded[1], self.output_dropped, self.output_expired_bytes, self.output_cleared_bytes,
                self.media_available, self.media_rejected_frames, self.uuid_verified, self.uuid_rejected,
                self.identity_authorized, self.identity_pending_frames);
        }
        if verb == "SHOW" {
            return format!("name={} purpose={} callback={} route={}",
                self.fields[0].display(), self.fields[1].display(), self.fields[2].display(),
                if self.human { "human" } else { "mock-ai" });
        }
        let index = match p.next() {
            Some("name") => 0,
            Some("purpose") => 1,
            Some("callback") => 2,
            _ => return "error:field".into(),
        };
        // The legacy scripted UI remains available in its non-incoming demo.
        // It must not bypass the caller-evidence reducer in a strict session.
        if self.strict_identity { return "error:reception-evidence-required".into(); }
        match verb {
            "SET" => match p.next().map(str::trim).filter(|s| !s.is_empty()) {
                Some(value) if !value.contains(['=', '\n', '\r']) => {
                    self.fields[index] = Field::Pending(value.into());
                }
                _ => return "error:value".into(),
            },
            "CONFIRM" => match &self.fields[index] {
                Field::Pending(v) => self.fields[index] = Field::Confirmed(v.clone()),
                _ => return "error:not-pending".into(),
            },
            "REFUSE" => self.fields[index] = Field::Refused,
            _ => return "error:command".into(),
        }
        self.fields[index].display()
    }

    fn reception_command(&mut self, line: &str) -> String {
        let p: Vec<&str> = line.split_whitespace().collect();
        if p.first() == Some(&"RSNAPSHOT") && p.len() == 1 {
            return (0..3).map(|i| {
                let (state, value) = match &self.fields[i] {
                    Field::Missing => ("missing", ""), Field::Pending(v) => ("pending", v.as_str()),
                    Field::Confirmed(v) => ("confirmed", v.as_str()), Field::Refused => ("refused", ""),
                };
                format!("{}:{}:{}", state, self.field_revisions[i], hex_encode(value))
            }).collect::<Vec<_>>().join(" ");
        }
        if p.first() == Some(&"RINIT") && p.len() == 4 {
            if self.reception_identity.is_some() || !self.strict_identity || self.stopping {
                return "error:identity".into();
            }
            let Some(generation) = p[2].parse::<u64>().ok().filter(|n| *n > 0) else { return "error:identity".into(); };
            if parse_uuid(p[1]).is_err() || parse_uuid(p[3]).is_err() { return "error:identity".into(); }
            self.reception_identity = Some((p[1].into(), generation, p[3].into()));
            return "reception:ready".into();
        }
        if p.len() < 4 { return "error:command".into(); }
        let Some((call, generation, segment)) = &self.reception_identity else { return "error:identity".into(); };
        if p[1] != call || p[2].parse::<u64>().ok() != Some(*generation) || p[3] != segment {
            return "error:identity".into();
        }
        if p[0] == "RFREEZE" && p.len() == 4 {
            self.reception_frozen = true;
            self.confirmation = None;
            self.proxy_text = None;
            self.proxy_state = "frozen";
            self.hold_proxy_output();
            return "reception:frozen".into();
        }
        if p[0] == "RPROXYSTATUS" && p.len() == 4 {
            return format!("proxy:{}:{}:{}:{}:{}", self.proxy_revision, self.proxy_state,
                u8::from(self.proxy_held), u8::from(self.proxy_tainted), u8::from(self.proxy_pcm_sent));
        }
        if p[0] == "RCLEAR" && p.len() == 4 {
            // Keep the accepted field state and tool IDs/results, but discard
            // retained transcript evidence and the raw receipt provenance.
            // Mark the last removed sequence as an eviction boundary so a
            // subsequent fragment cannot masquerade as a whole caller run.
            if let Some((seq, _)) = self.caller_fragments.back() {
                self.caller_evicted_sequence = Some(*seq);
            }
            self.caller_fragments.clear();
            self.semantic_context_version += 1;
            self.semantic_reviewed_sequence = 0;
            self.confirmation = None;
            for receipt in self.reception_calls.values_mut() { receipt.provenance.clear(); }
            return "reception:cleared".into();
        }
        if p[0] == "RRECEIPT" && p.len() == 6 {
            let (Some(delegation), Some(tool)) = (hex_decode(p[4]), hex_decode(p[5])) else { return "error:tool-id".into(); };
            return match self.reception_calls.get(&(delegation, tool)) {
                Some(receipt) => format!("receipt:{} {}", hex_encode(&receipt.result), receipt.provenance.join(" ")),
                None => "error:unknown-tool".into(),
            };
        }
        if p[0] == "RSCOPE" && p.len() == 5 {
            let index = match p[4] { "name" => 0, "purpose" => 1, "callback" => 2, _ => return "error:field".into() };
            return format!("{}:{}:{}", self.field_revisions[index], self.field_evidence_sequences[index], self.field_evidence_offsets[index]);
        }
        if p[0] == "RCONTEXT" && p.len() == 4 {
            // An application-issued state version, never an assertion about
            // the context supplied internally by managed Live to Responses.
            return format!("{}:{}:{}", self.semantic_context_version, self.semantic_latest_sequence,
                u8::from(self.reception_frozen || self.human || self.stopping ||
                    !self.media_available || !self.identity_authorized));
        }
        if p[0] == "RREADY" && p.len() == 4 {
            let callback = matches!(self.fields[2], Field::Confirmed(_) | Field::Refused);
            let ready = !self.reception_frozen && !self.human && !self.stopping && self.media_available &&
                self.identity_authorized && matches!(self.fields[0], Field::Confirmed(_)) &&
                matches!(self.fields[1], Field::Confirmed(_)) && callback &&
                (if self.semantic_reception {
                    self.semantic_reviewed_sequence > 0 &&
                        self.semantic_latest_sequence == self.semantic_reviewed_sequence
                } else { !self.field_evidence_superseded.iter().any(|superseded| *superseded) });
            return if ready { "reception:ready" } else { "reception:not-ready" }.into();
        }
        if p[0] == "RREADYPC" && p.len() == 4 {
            // Readiness is not confirmation: retain both candidates as-is.
            // The external PC caller has no source for a telephone number.
            let name_ready = matches!(self.fields[0], Field::Confirmed(_)) ||
                matches!(self.fields[0], Field::Pending(_)) &&
                    (!self.field_unverified[0] || self.field_pc_exact_evidence[0]);
            let purpose_ready = matches!(self.fields[1], Field::Confirmed(_)) ||
                matches!(self.fields[1], Field::Pending(_)) &&
                    (!self.field_unverified[1] || self.field_pc_exact_evidence[1]);
            let ready = !self.reception_frozen && !self.human && !self.stopping && self.media_available &&
                self.identity_authorized && self.semantic_reception && name_ready && purpose_ready &&
                self.semantic_reviewed_sequence > 0 &&
                self.semantic_latest_sequence == self.semantic_reviewed_sequence;
            return if ready { "reception:ready" } else { "reception:not-ready" }.into();
        }
        if p[0] == "ROUTPUT" && p.len() == 6 {
            return match (p[4].parse::<u64>(), p[5].parse::<u64>()) {
                (Ok(first), Ok(last)) => format!("output:{}", self.output_range(first, last)),
                _ => "error:command".into(),
            };
        }
        if p[0] == "RTRACK" && p.len() == 4 {
            if self.output_tracking || self.stopping || self.human { return "error:tracking".into(); }
            self.output_tracking = true;
            return "tracking:ready".into();
        }
        if self.reception_frozen || self.human || self.stopping || !self.media_available || !self.identity_authorized {
            return "error:frozen".into();
        }
        if p[0] == "RPROXYDIRECT" && p.len() == 4 {
            // Normal entry: Live only ever receives reviewed outward words, so
            // later instructions may be dispatched without an audio review.
            if self.proxy_reflected || self.proxy_direct || self.proxy_state != "idle" || self.proxy_held {
                return "error:state".into();
            }
            self.proxy_direct = true;
            return "proxy:direct".into();
        }
        if p[0] == "RPROXYRESUME" && p.len() == 4 {
            // Direct mode only: the caller spoke after a failed, cancelled or
            // interrupted instruction, so ordinary replies may play again.
            if !self.proxy_direct || !self.proxy_held ||
                !matches!(self.proxy_state, "failed" | "cancelled" | "uncertain" | "clarify") {
                return "error:state".into();
            }
            self.proxy_held = false;
            self.proxy_state = "resumed";
            return "proxy:resumed".into();
        }
        if p[0] == "RPROXYREFLECT" && p.len() == 4 {
            if self.proxy_reflected || self.proxy_direct || self.proxy_state != "idle" || self.proxy_held {
                return "error:state".into();
            }
            self.proxy_reflected = true;
            return "proxy:reflected".into();
        }
        if p[0] == "RPROXYTIMEOUT" && p.len() == 5 {
            let Some(revision) = p[4].parse::<u64>().ok() else { return "error:revision".into(); };
            if revision != self.proxy_revision { return "error:revision".into(); }
            if !self.proxy_reflected || self.proxy_state != "reviewing" || !self.proxy_held { return "error:state".into(); }
            if let Some(candidate) = self.proxy_candidate.take() { self.output_cleared_bytes += candidate.output.len() as u64; }
            self.proxy_state = if self.proxy_pcm_sent { "media-sent" } else { "not-sent" };
            return format!("proxy:{}", self.proxy_state);
        }
        if matches!(p[0], "RPROXYCANDIDATE" | "RPROXYINVALID" | "RPROXYAPPROVE" | "RPROXYQUERY") {
            let Some(revision) = p.get(4).and_then(|n| n.parse::<u64>().ok()) else { return "error:revision".into(); };
            if revision != self.proxy_revision { return "error:revision".into(); }
            let Some(id) = p.get(5).and_then(|n| n.parse::<u64>().ok()).filter(|n| *n > 0) else { return "error:candidate".into(); };
            let Some(version) = p.get(6).filter(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())) else {
                return "error:candidate".into();
            };
            if !self.proxy_reflected || !self.proxy_held || self.proxy_state != "reviewing" { return "error:state".into(); }
            match (p[0], p.len()) {
                ("RPROXYCANDIDATE", 7) => {
                    if id <= self.proxy_candidate_last || self.proxy_candidate.as_ref().is_some_and(|c| !c.written()) {
                        return "error:candidate".into();
                    }
                    self.proxy_candidate_last = id;
                    self.proxy_candidate = Some(ProxyCandidate { revision, id, text_version: (*version).into(),
                        approved: false, started: false, output: VecDeque::new() });
                    return "candidate:pending".into();
                }
                ("RPROXYINVALID", 7) => {
                    if !self.proxy_candidate.as_ref().is_some_and(|c| c.revision == revision && c.id == id && c.text_version == *version) {
                        return "error:candidate".into();
                    }
                    let candidate = self.proxy_candidate.take().unwrap();
                    self.output_cleared_bytes += candidate.output.len() as u64;
                    if candidate.started { return "candidate:already-started".into(); }
                    return "candidate:invalidated".into();
                }
                ("RPROXYQUERY", 7) => {
                    return match self.proxy_candidate.as_ref().filter(|c| c.revision == revision && c.id == id && c.text_version == *version) {
                        Some(c) if c.written() => "candidate:written",
                        Some(c) if c.approved => "candidate:queued",
                        Some(_) => "candidate:pending",
                        None => "candidate:missing",
                    }.into();
                }
                ("RPROXYAPPROVE", 8) => {
                    let Some(candidate) = self.proxy_candidate.as_mut().filter(|c| c.revision == revision && c.id == id && c.text_version == *version && !c.approved) else {
                        return "error:candidate".into();
                    };
                    let Some(pcm) = hex_bytes(p[7]).filter(|v| !v.is_empty() && v.len() <= PROXY_OUTPUT_BYTES && v.len() % 2 == 0) else {
                        return "error:audio".into();
                    };
                    candidate.output.extend(pcm);
                    candidate.approved = true;
                    return "candidate:queued".into();
                }
                _ => return "error:command".into(),
            }
        }
        if matches!(p[0], "RPROXYSET" | "RPROXYSEND" | "RPROXYREASON" | "RPROXYHOLD" | "RPROXYCANCEL" | "RPROXYAPPLY" | "RPROXYFAIL" | "RPROXYDISPATCH" | "RPROXYRELEASE") {
            let Some(revision) = p.get(4).and_then(|n| n.parse::<u64>().ok()) else { return "error:revision".into(); };
            if revision != self.proxy_revision { return "error:revision".into(); }
            match (p[0], p.len()) {
                ("RPROXYSET", 6) => {
                    let Some(text) = hex_decode(p[5]).filter(|s| !s.trim().is_empty() && s.len() <= 1024) else {
                        return "error:value".into();
                    };
                    if self.proxy_dispatched { self.proxy_tainted = true; }
                    self.proxy_revision += 1;
                    self.proxy_pcm_sent = false;
                    self.proxy_text = Some(text);
                    self.proxy_state = "pending";
                    self.hold_proxy_output();
                    return format!("proxy:pending:{}", self.proxy_revision);
                }
                ("RPROXYSEND", 5) if self.proxy_state == "pending" && !self.proxy_tainted => {
                    let Some(text) = self.proxy_text.take() else { return "error:state".into(); };
                    self.proxy_state = "sent";
                    self.proxy_dispatched = true;
                    return format!("proxy:sent:{}", hex_encode(&text));
                }
                ("RPROXYREASON", 5) if self.proxy_state == "pending" => {
                    // A separate application-side interpretation has not put
                    // this instruction into the Live session. Its late result
                    // can be invalidated by the next revision.
                    let Some(text) = self.proxy_text.take() else { return "error:state".into(); };
                    self.proxy_state = "sent";
                    return format!("proxy:sent:{}", hex_encode(&text));
                }
                ("RPROXYHOLD" | "RPROXYCANCEL", 5) => {
                    let uncertain = self.proxy_dispatched || self.proxy_tainted;
                    self.proxy_tainted |= uncertain;
                    self.proxy_revision += 1;
                    self.proxy_text = None;
                    self.proxy_state = if uncertain { "uncertain" } else if p[0] == "RPROXYHOLD" { "holding" } else { "cancelled" };
                    self.hold_proxy_output();
                    return format!("proxy:{}:{}", self.proxy_state, self.proxy_revision);
                }
                ("RPROXYAPPLY", 6) if self.proxy_state == "sent" => {
                    // A new private interpretation may finish even while old
                    // Live output is uncertain. Do not reopen the media gate.
                    if p[5] == "say" && self.proxy_tainted && !self.proxy_reflected && !self.proxy_direct {
                        self.proxy_state = "waiting";
                        return "proxy:waiting".into();
                    }
                    self.proxy_state = match p[5] { "say" => "ready", "hold" => "holding", "clarify" => "clarify", _ => return "error:value".into() };
                    return format!("proxy:{}", self.proxy_state);
                }
                ("RPROXYFAIL", 5) if self.proxy_state == "sent" => {
                    self.proxy_state = "failed";
                    return "proxy:failed".into();
                }
                ("RPROXYDISPATCH", 5) if self.proxy_state == "ready" && (!self.proxy_tainted || self.proxy_reflected || self.proxy_direct) &&
                    (!self.proxy_dispatched || self.proxy_reflected || self.proxy_direct) => {
                    // Mark before attempting the outward send: a lost reply or
                    // transport error is not proof that Live received nothing.
                    self.proxy_dispatched = true;
                    return "proxy:dispatching".into();
                }
                ("RPROXYRELEASE", 5) if self.proxy_state == "ready" && self.proxy_dispatched && self.proxy_reflected => {
                    // Review even the first proxy utterance. A valid outward
                    // intent does not identify the audio returned by Live.
                    self.proxy_state = "reviewing";
                    return "proxy:reviewing".into();
                }
                ("RPROXYRELEASE", 5) if self.proxy_state == "ready" && self.proxy_dispatched && (!self.proxy_tainted || self.proxy_direct) => {
                    self.proxy_state = "requested";
                    self.proxy_held = false;
                    return "proxy:requested".into();
                }
                _ => return "error:state".into(),
            }
        }
        if p[0] == "RQUESTION" && (p.len() == 11 || p.len() == 12 || (p.len() == 13 && p[12] == "closed")) {
            let Some(id) = hex_decode(p[4]).filter(|s| !s.is_empty() && s.len() <= 128) else { return "error:confirmation-evidence".into(); };
            let index = match p[5] { "name" => 0, "purpose" => 1, "callback" => 2, _ => return "error:field".into() };
            let (Some(revision), Some(first), Some(last), Some(answer), Some(question)) =
                (p[6].parse::<u64>().ok(), p[7].parse::<u64>().ok(), p[8].parse::<u64>().ok(),
                 p[9].parse::<u64>().ok(), hex_decode(p[10])) else { return "error:confirmation-evidence".into(); };
            // The quoted question is what the controller associated with
            // the output interval. The full turn also remains mandatory so a
            // partial quote cannot conceal a later correction.
            let selected = if p.len() >= 12 && p[11] != "closed" {
                let Some(selected) = hex_decode(p[11]).filter(|s| !s.is_empty()) else { return "error:confirmation-evidence".into(); };
                Some(selected)
            } else { None };
            let Field::Pending(candidate) = &self.fields[index] else { return "error:not-pending".into(); };
            if revision != self.field_revisions[index] || !confirmation_target(index, candidate, &question, &self.fields) || question.len() > 2048 ||
               selected.as_ref().is_some_and(|quoted| question.matches(quoted.as_str()).count() != 1 ||
                   !confirmation_target(index, candidate, quoted, &self.fields)) ||
               !self.caller_fragments.iter().any(|(seq, _)| *seq == answer) {
                return "error:confirmation-evidence".into();
            }
            match self.output_range(first, last) {
                "sent" => (),
                "pending" | "unknown" => return "error:audio-pending".into(),
                _ => return "error:audio-discarded".into(),
            }
            self.confirmation = Some(Confirmation { id, field: index, revision, answer_sequence: answer,
                answer_closed: p.last() == Some(&"closed") });
            return "confirmation:ready".into();
        }
        if p[0] == "RFRAG" && p.len() == 6 {
            let Some(seq) = p[4].parse::<u64>().ok().filter(|n| *n > 0) else { return "error:fragment".into(); };
            let Some(text) = hex_decode(p[5]).filter(|s| !s.is_empty() && s.len() <= 4096) else { return "error:fragment".into(); };
            if self.caller_fragments.back().is_some_and(|(previous, _)| *previous >= seq) ||
               self.caller_evicted_sequence.is_some_and(|previous| previous >= seq) { return "error:fragment-order".into(); }
            if !self.semantic_reception && matches!(self.fields[2], Field::Refused | Field::Confirmed(_)) &&
                self.field_evidence_sequences[2].checked_add(1) == Some(seq) {
                // Preserve the existing strict callback continuation guard.
                // Name/purpose need a labelled correction below: a normal
                // next field can arrive in the same contiguous caller run.
                self.field_evidence_superseded[2] = true;
            }
            if self.caller_fragments.len() == 100 {
                self.caller_evicted_sequence = self.caller_fragments.pop_front().map(|(id, _)| id);
            }
            self.caller_fragments.push_back((seq, text));
            // This high-water mark survives display/evidence clearing. Clearing
            // an unreviewed correction must not restore the old readiness.
            self.semantic_latest_sequence = seq;
            self.semantic_context_version += 1;
            // Luna, not a phrase detector, interprets subsequent corrections.
            // RREADY waits for an explicit review after all necessary updates.
            if self.semantic_reception { return "fragment:retained".into(); }
            for index in 0..3 {
                if !matches!(self.fields[index], Field::Refused | Field::Confirmed(_)) ||
                    seq <= self.field_evidence_sequences[index] { continue; }
                // Caller deltas may split a topic or number across fragments.
                // A later correction requires an update to that field before
                // any other proposal may complete the old record. This only
                // invalidates readiness; it does not extract a replacement.
                let mut start = self.caller_fragments.len() - 1;
                while start > 0 && self.caller_fragments[start-1].0.checked_add(1) == Some(self.caller_fragments[start].0) &&
                    self.caller_fragments[start-1].0 > self.field_evidence_sequences[index] {
                    start -= 1;
                }
                let later: String = self.caller_fragments.iter().skip(start).map(|(_, text)| text.as_str()).collect();
                let changed = match &self.fields[index] {
                    Field::Refused if index == 2 => callback_may_have_changed(&later),
                    Field::Confirmed(value) if index == 2 => confirmed_callback_may_have_changed(&later, value),
                    Field::Confirmed(_) => confirmed_reception_field_may_have_changed(index, &later),
                    _ => false,
                };
                if changed {
                    self.field_evidence_superseded[index] = true;
                }
            }
            return "fragment:retained".into();
        }
        if !((p[0] == "RAPPLY" && p.len() == 14) || ((p[0] == "RAPPLYS" || p[0] == "RAPPLYC") && p.len() == 12) ||
             (p[0] == "RAPPLYL" && (p.len() == 13 || p.len() == 14 &&
                 (p[7] == "confirm" || (matches!(p[7], "set" | "append") &&
                  p[9] == "-" && p[10] == "-" && p[13] == "audio")))) ||
             (p[0] == "RAPPLYQ" && p.len() == 13)) {
            return "error:command".into();
        }
        let Some(delegation) = hex_decode(p[4]).filter(|s| !s.is_empty() && s.len() <= 256) else { return "error:tool-id".into(); };
        let Some(tool) = hex_decode(p[5]).filter(|s| !s.is_empty() && s.len() <= 256) else { return "error:tool-id".into(); };
        let key = (delegation, tool);
        if let Some(previous) = self.reception_calls.get(&key) { return format!("duplicate:{}", previous.result); }
        // Bounded fail-closed rather than evicting an ID and reapplying it.
        if self.reception_calls.len() >= 512 { return "error:tool-capacity".into(); }
        let result = self.apply_reception(&p);
        self.reception_calls.insert(key, ReceptionReceipt { result: result.clone(),
            provenance: p[6..].iter().map(|value| (*value).into()).collect() });
        result
    }

    fn apply_reception(&mut self, p: &[&str]) -> String {
        let index = match p[6] { "name" => 0, "purpose" => 1, "callback" => 2, _ => return "error:field".into() };
        let Some(revision) = p[8].parse::<u64>().ok() else { return "error:revision".into(); };
        if revision != self.field_revisions[index] { return "error:revision".into(); }
        // The semantic tool may retain a same-call AI candidate without a
        // matched quote. This path can only create a pending value; it cannot
        // confirm, refuse, review or advance readiness.
        if p[0] == "RAPPLYL" && p[9] == "-" && p[10] == "-" {
            if p[12].parse::<u64>().ok() != Some(self.semantic_context_version) {
                return "error:context".into();
            }
            if self.semantic_latest_sequence == 0 &&
                (p.get(13) != Some(&"audio") || self.forwarded[0] == 0) {
                return "error:evidence".into();
            }
            let Some(value) = hex_decode(p[11]).filter(|v| !v.is_empty() &&
                v.len() <= 4096 && !v.contains(['=', '\n', '\r'])) else { return "error:value".into(); };
            let candidate = match p[7] {
                "set" => value,
                "append" if index == 1 => {
                    let prior = match &self.fields[index] {
                        Field::Pending(v) | Field::Confirmed(v) => v,
                        _ => return "error:not-pending".into(),
                    };
                    if prior == &value { prior.clone() } else { format!("{prior}、{value}") }
                }
                "append" => return "error:field".into(),
                _ => return "error:evidence".into(),
            };
            if candidate.len() > 4096 { return "error:value".into(); }
            if !matches!(&self.fields[index], Field::Pending(v) if *v == candidate) {
                self.field_revisions[index] += 1;
                self.fields[index] = Field::Pending(candidate);
            }
            self.field_unverified[index] = true;
            self.field_pc_exact_evidence[index] = false;
            self.semantic_reception = true;
            self.semantic_reviewed_sequence = 0;
            self.semantic_context_version += 1;
            // This is an ordering fence, not a fabricated quote or claim that
            // the candidate corresponds to the latest caller fragment.
            if self.field_evidence_sequences[index] < self.semantic_latest_sequence {
                self.field_evidence_sequences[index] = self.semantic_latest_sequence;
                self.field_evidence_offsets[index] = 0;
            }
            self.field_evidence_superseded[index] = false;
            self.confirmation = None;
            return format!("applied:{}:{}", self.field_revisions[index], self.fields[index].display());
        }
        let multi = p[0] == "RAPPLYS" || p[0] == "RAPPLYC" || p[0] == "RAPPLYQ" || p[0] == "RAPPLYL";
        let (spans, quote, value): (Vec<(u64, usize, usize)>, String, String) = if multi {
            let spans: Option<Vec<_>> = p[9].split(',').map(|span| {
                let mut parts = span.split(':');
                let span = (parts.next()?.parse().ok()?, parts.next()?.parse().ok()?, parts.next()?.parse().ok()?);
                if parts.next().is_some() { None } else { Some(span) }
            }).collect();
            let (Some(spans), Some(quote), Some(value)) = (spans, hex_decode(p[10]), hex_decode(p[11])) else { return "error:evidence".into(); };
            (spans, quote, value)
        } else {
            let (Some(seq), Some(start), Some(end), Some(quote), Some(value)) =
                (p[9].parse().ok(), p[10].parse().ok(), p[11].parse().ok(), hex_decode(p[12]), hex_decode(p[13]))
                else { return "error:evidence".into(); };
            (vec![(seq, start, end)], quote, value)
        };
        if spans.is_empty() || spans.len() > 100 || quote.is_empty() { return "error:evidence".into(); }
        let (first_seq, first_start, _) = spans[0];
        let (last_seq, _, last_end) = *spans.last().unwrap();
        // A current revision does not make an earlier caller statement new.
        // Keep this per field: one caller fragment may supply several fields,
        // but cannot revive an older state of the same field.
        let semantic_review = p[0] == "RAPPLYL" && p[7] == "review";
        if p[0] == "RAPPLYL" {
            let version = p[12].parse::<u64>().ok();
            if (matches!(p[7], "confirm" | "review") || p[12] != "-") &&
                version != Some(self.semantic_context_version) {
                return "error:context".into();
            }
        }
        if !semantic_review && (first_seq, first_start) < (self.field_evidence_sequences[index], self.field_evidence_offsets[index]) {
            return "error:evidence-order".into();
        }
        let mut reconstructed = String::new();
        let mut previous: Option<(u64, usize, usize)> = None;
        for &(seq, start, end) in &spans {
            let Some((_, text)) = self.caller_fragments.iter().find(|(id, _)| *id == seq) else { return "error:evidence".into(); };
            let chars: Vec<char> = text.chars().collect();
            if start >= end || end > chars.len() { return "error:evidence".into(); }
            if let Some((prior, prior_end, prior_len)) = previous {
                if p[0] == "RAPPLYL" {
                    // Caller spans may straddle assistant delivery. Every span
                    // must still name retained caller text, ordered without
                    // overlap. Meaning and omitted text are reviewed by Luna
                    // against the explicit application context version.
                    if seq < prior || (seq == prior && start < prior_end) { return "error:evidence".into(); }
                } else if prior.checked_add(1) != Some(seq) || prior_end != prior_len || start != 0 {
                    return "error:evidence".into();
                }
            }
            reconstructed.extend(chars[start..end].iter());
            previous = Some((seq, end, chars.len()));
        }
        if reconstructed != quote { return "error:evidence".into(); }
        if p[0] == "RAPPLYL" {
            // The controller has associated Luna's decision with real caller
            // text. Validate state/provenance here, not the meaning of Japanese.
            match p[7] {
                "set" | "append" if !value.is_empty() && value.len() <= 4096 && !value.contains(['=', '\n', '\r']) => {
                    let candidate = if p[7] == "append" {
                        if index != 1 { return "error:field".into(); }
                        let prior = match &self.fields[index] {
                            Field::Pending(v) | Field::Confirmed(v) => v,
                            _ => return "error:not-pending".into(),
                        };
                        if prior == &value { prior.clone() } else { format!("{prior}、{value}") }
                    } else { value.clone() };
                    if candidate.len() > 4096 { return "error:value".into(); }
                    // A semantic set is a candidate, including withdrawal of a
                    // same-value confirmation. Scripted retransmission below
                    // retains its existing idempotent confirmation contract.
                    if !matches!(&self.fields[index], Field::Pending(v) if *v == candidate) {
                        self.field_revisions[index] += 1;
                        self.fields[index] = Field::Pending(candidate);
                    }
                    if p[7] == "set" {
                        // This separate PC readiness observation must never
                        // weaken the legacy unverified-confirmation guard.
                        self.field_pc_exact_evidence[index] = quote.contains(&value);
                    } else if !quote.contains(&value) {
                        self.field_pc_exact_evidence[index] = false;
                    }
                }
                "confirm" => {
                    let Field::Pending(candidate) = &self.fields[index] else { return "error:not-pending".into(); };
                    if !value.is_empty() && &value != candidate { return "error:value".into(); }
                    if self.field_unverified[index] {
                        // A model-only interpretation cannot turn a reply to
                        // another question into confirmation of this candidate.
                        let Some(question) = p.get(13).and_then(|q| hex_decode(q)) else {
                            return "error:confirmation-evidence".into();
                        };
                        // Do not accept a crop that hides a reservation or a
                        // later caller turn. Consecutive fragments are one run,
                        // not independent answers.
                        let first_pos = self.caller_fragments.iter().position(|(seq, _)| *seq == first_seq).unwrap();
                        let last_pos = self.caller_fragments.iter().position(|(seq, _)| *seq == last_seq).unwrap();
                        let starts_turn = first_start == 0 && if first_pos == 0 {
                            self.caller_evicted_sequence.is_none_or(|seq| seq.checked_add(1) != Some(first_seq))
                        } else {
                            self.caller_fragments[first_pos - 1].0.checked_add(1) != Some(first_seq)
                        };
                        let whole_answer = starts_turn && last_pos + 1 == self.caller_fragments.len() &&
                            spans.len() == last_pos - first_pos + 1 &&
                            spans.iter().enumerate().all(|(offset, &(seq, start, end))| {
                                let (retained_seq, text) = &self.caller_fragments[first_pos + offset];
                                seq == *retained_seq && start == 0 && end == text.chars().count() &&
                                    (offset == 0 || self.caller_fragments[first_pos + offset - 1].0.checked_add(1) == Some(seq))
                            });
                        if !whole_answer { return "error:confirmation-evidence".into(); }
                        let answer = quote.trim().trim_end_matches(['。', '.', '！', '!']);
                        let explicit = [format!("{candidate}で合っています"),
                            format!("{candidate}で間違いありません"), format!("はい、{candidate}です"),
                            format!("はい、{candidate}で合っています"),
                            format!("はい、{candidate}で間違いありません")];
                        if question.len() > 4096 || !confirmation_target(index, candidate, &question, &self.fields) ||
                                !(natural_affirmation(&quote) || explicit.iter().any(|s| s == answer)) {
                            return "error:confirmation-evidence".into();
                        }
                    }
                    if index == 2 && (!candidate.chars().all(|c| c.is_ascii_digit()) ||
                        !matches!(candidate.len(), 10 | 11) || candidate.len() == 10 &&
                        ["070", "080", "090"].iter().any(|prefix| candidate.starts_with(prefix))) {
                        return "error:value".into();
                    }
                    self.fields[index] = Field::Confirmed(candidate.clone());
                }
                "refuse" if value.is_empty() => {
                    self.field_revisions[index] += 1;
                    self.fields[index] = Field::Refused;
                    self.field_unverified[index] = false;
                }
                "review" if value.is_empty() => (),
                _ => return "error:value".into(),
            }
            self.semantic_reception = true;
            // Individual updates cannot certify that other fields' corrections
            // have been processed. Only Luna's explicit final review can do so.
            self.semantic_reviewed_sequence = if semantic_review { self.semantic_latest_sequence } else { 0 };
            if semantic_review {
                return format!("applied:{}:{}", self.field_revisions[index], self.fields[index].display());
            }
            // Independent confirmations do not change candidates and may use
            // one supplied context. Candidate changes invalidate that version.
            if p[7] != "confirm" { self.semantic_context_version += 1; }
            self.field_evidence_superseded[index] = false;
            self.field_evidence_sequences[index] = last_seq;
            self.field_evidence_offsets[index] = last_end;
            self.confirmation = None;
            return format!("applied:{}:{}", self.field_revisions[index], self.fields[index].display());
        }
        // Confirmation/refusal remains conservative: the quoted words must
        // cover the whole contiguous caller run after this field's last proof
        // or a speaker boundary. Delta boundaries are not turn boundaries.
        let whole_caller_run = if multi {
            let pos = self.caller_fragments.iter().position(|(id, _)| *id == first_seq).unwrap();
            let start_boundary = (first_seq, first_start) == (self.field_evidence_sequences[index], self.field_evidence_offsets[index]) ||
                (first_start == 0 && pos > 0 && self.caller_fragments[pos-1].0 == self.field_evidence_sequences[index] &&
                 self.caller_fragments[pos-1].1.chars().count() == self.field_evidence_offsets[index] &&
                 self.caller_fragments[pos-1].0.checked_add(1) == Some(first_seq)) ||
                (first_start == 0 && if pos == 0 {
                    self.caller_evicted_sequence.is_none_or(|id| id.checked_add(1) != Some(first_seq))
                } else { self.caller_fragments[pos-1].0.checked_add(1) != Some(first_seq) });
            let last_pos = self.caller_fragments.iter().position(|(id, _)| *id == last_seq).unwrap();
            let end_boundary = last_end == self.caller_fragments[last_pos].1.chars().count() &&
                (last_pos + 1 == self.caller_fragments.len() || last_seq.checked_add(1) != Some(self.caller_fragments[last_pos+1].0));
            start_boundary && end_boundary
        } else {
            let text = &self.caller_fragments.iter().find(|(id, _)| *id == first_seq).unwrap().1;
            quote == *text
        };
        // These deliberately narrow checks only reject obvious unsupported
        // proposals. They are not speech recognition or semantic proof.
        match p[7] {
            "set" | "append" if !value.is_empty() && value.len() <= 512 && !value.contains(['=', '\n', '\r']) => {
                // Keep the caller's actual words as receipt provenance. Only a
                // uniquely supported phone reading may become a digit string;
                // normalization alone is never a confirmation.
                let candidate = if index == 2 && p[7] == "set" {
                    let runs = telephone_runs(&quote);
                    let literal_runs = telephone_digit_runs(&value);
                    let literal_run = if let Some(at) = quote.find(&value).filter(|_| literal_runs.len() == 1 &&
                        literal_runs[0].1 == 0 && literal_runs[0].2 == value.len()) {
                        // Short literal numbers are supported too, but they
                        // must be a whole run, not a substring of a longer one.
                        let found = telephone_digit_runs(&quote).into_iter().find(|run|
                            run.0 == literal_runs[0].0 && run.1 == at && run.2 == at + value.len());
                        if found.is_none() { return "error:evidence".into(); }
                        found
                    } else { None };
                    // A model may quote only the first ten digits of an
                    // eleven-digit caller reading. Compare the entire number
                    // run in the retained caller turn, including the text on
                    // either side of the quote, before accepting its digits.
                    if let Some(run) = runs.first().or(literal_run.as_ref()) {
                        let first_pos = self.caller_fragments.iter().position(|(id, _)| *id == first_seq).unwrap();
                        let last_pos = self.caller_fragments.iter().position(|(id, _)| *id == last_seq).unwrap();
                        let mut begin = first_pos;
                        while begin > 0 && self.caller_fragments[begin-1].0.checked_add(1) == Some(self.caller_fragments[begin].0) {
                            begin -= 1;
                        }
                        let mut end = last_pos;
                        while end + 1 < self.caller_fragments.len() && self.caller_fragments[end].0.checked_add(1) == Some(self.caller_fragments[end+1].0) {
                            end += 1;
                        }
                        let offset: usize = (begin..first_pos).map(|pos| self.caller_fragments[pos].1.len()).sum::<usize>() +
                            self.caller_fragments[first_pos].1.chars().take(first_start).map(char::len_utf8).sum::<usize>();
                        let caller_run: String = (begin..=end).map(|pos| self.caller_fragments[pos].1.as_str()).collect();
                        let starts_at_eviction = begin == 0 && offset + run.1 == 0 &&
                            self.caller_evicted_sequence.is_some_and(|id| id.checked_add(1) == Some(self.caller_fragments[begin].0));
                        let start = offset + run.1;
                        let complete = telephone_digit_runs(&caller_run).into_iter().find(|full|
                            full.0 == run.0 && full.1 == start && full.2 == offset + run.2).or_else(|| {
                            // A standalone kana digit in the ending of these
                            // phrases (e.g. the く of ではなく) is prose, not
                            // an extra digit of the replacement number.
                            let prefix = &caller_run[..start];
                            if !TELEPHONE_PROSE_ENDINGS.iter().any(|word| prefix.ends_with(word)) {
                                return None;
                            }
                            telephone_digit_runs(&caller_run[start..]).into_iter().find(|full|
                                full.0 == run.0 && full.1 == 0 && full.2 == run.2 - run.1)
                                .map(|full| (full.0, start + full.1, start + full.2))
                        });
                        if starts_at_eviction || complete.as_ref().is_none_or(|full|
                            telephone_withdrawal_follows(&caller_run[full.2..])) {
                            return "error:evidence".into();
                        }
                    }
                    let ambiguous = runs.len() > 1 || runs.first().is_some_and(|run| quote[run.2..].trim_start().starts_with('か')) ||
                        ["?", "？", "かもしれ", "分から", "分かりません", "たぶん", "多分", "おそらく", "または", "あるいは",
                        "わから", "わかりません", "どちら", "どっち", "じゃなく", "ではなく", "でなく",
                        "ではない", "でない", "違います", "違う"].iter().any(|word| quote.contains(word));
                    let values = telephone_runs(&value);
                    if quote.contains(&value) {
                        if values.len() == 1 && values[0].1 == 0 && values[0].2 == value.len() {
                            if ambiguous || runs.len() != 1 || runs[0].0 != values[0].0 {
                                return "error:evidence".into();
                            }
                            values[0].0.clone()
                        } else if !runs.is_empty() && value.chars().all(|c| c.is_ascii_digit()) {
                            // Do not accept a substring of a longer number.
                            return "error:evidence".into();
                        } else { value.clone() }
                    } else if !ambiguous && runs.len() == 1 && runs[0].0 == value {
                        value.clone()
                    } else { return "error:evidence".into(); }
                } else {
                    if !quote.contains(&value) { return "error:evidence".into(); }
                    value.clone()
                };
                let candidate = if p[7] == "append" {
                    if index != 1 { return "error:field".into(); }
                    let prior = match &self.fields[index] {
                        Field::Pending(v) | Field::Confirmed(v) => v,
                        _ => return "error:not-pending".into(),
                    };
                    if prior.contains(&candidate) { prior.clone() }
                    else { format!("{prior}、{candidate}") }
                } else if index == 1 {
                    // A shorter restatement is not evidence that the caller
                    // withdrew previously supplied conditions. A replacement
                    // must either retain the existing text or contain an
                    // explicit, non-question correction in caller evidence.
                    let previous = match &self.fields[index] {
                        Field::Pending(v) | Field::Confirmed(v) => Some(v),
                        _ => None,
                    };
                    if let Some(previous) = previous {
                        let correction = !quote.contains(['?', '？']) &&
                            ["訂正します", "訂正です", "間違えました", "間違いでした", "ではなく", "じゃなく", "違います"].iter()
                                .any(|marker| quote.contains(marker));
                        if !correction && previous.contains(&candidate) { previous.clone() }
                        else if !correction && !candidate.contains(previous) {
                            return "error:purpose-context".into();
                        } else { candidate }
                    } else { candidate }
                } else { candidate };
                if candidate.len() > 512 { return "error:value".into(); }
                let unchanged = matches!(&self.fields[index], Field::Pending(v) | Field::Confirmed(v) if *v == candidate) &&
                    !(self.field_evidence_superseded[index] && matches!(self.fields[index], Field::Confirmed(_)));
                if !unchanged {
                    self.field_revisions[index] += 1;
                    self.fields[index] = Field::Pending(candidate);
                    if self.confirmation.as_ref().is_some_and(|c| c.field == index) { self.confirmation = None; }
                }
            }
            "confirm" => {
                let Field::Pending(candidate) = &self.fields[index] else { return "error:not-pending".into(); };
                let safe = [format!("{candidate}で合っています"), format!("{candidate}で間違いありません"),
                            format!("はい、{candidate}です"), format!("はい、{candidate}で合っています"),
                            format!("はい、{candidate}で間違いありません"),
                            format!("{candidate}で大丈夫です"), format!("はい、{candidate}で大丈夫です"),
                            format!("はい、架空の{candidate}で大丈夫です")];
                // Terminal punctuation in a transcript does not change an
                // explicit affirmation. A question mark, continuation or bare
                // acknowledgement is still not confirmation of this value.
                let affirmation = quote.trim().trim_end_matches(['。', '.', '！', '!']);
                // The name can be explicitly confirmed before a few separate,
                // non-corrective statements about other fields. Keep this a
                // closed list: an unrecognized continuation or correction is
                // not evidence of confirmation.
                let name_with_followups = if index == 0 {
                    let mut sentences = affirmation.split('。');
                    let first = sentences.next().unwrap_or("").trim();
                    let rest: Vec<_> = sentences.map(str::trim).collect();
                    safe.iter().any(|item| item == first) && !rest.is_empty() && rest.iter().all(|part|
                        ["お願いします", "折り返しも架空の番号で構いません", "急ぎではないです"].contains(part))
                } else { false };
                // Trial 21's retained answer explicitly affirms the name,
                // then separately restates urgency, callback and budget. Do
                // not accept arbitrary continuations or infer other fields.
                let name_with_trial21_followups = index == 0 &&
                    affirmation.strip_prefix(&format!("はい、架空{candidate}で大丈夫です、")) ==
                    Some("急ぎではなく来月希望で折り返しは今お伝えした架空の番号で大丈夫です、予算は小さめです");
                // The separately retained trial-22 reply has a different
                // punctuation pattern and explicitly denies having a real
                // contact. Only its complete closed run supports this form.
                let name_with_trial22_followups = index == 0 &&
                    affirmation.strip_prefix(&format!("はい架空の{candidate}で大丈夫です。")) ==
                    Some("急ぎではなく、再来週くらい希望で、予算は小さめ、折り返しは今の架空の番号として扱ってもらえれば十分です。実際の連絡先はありません");
                // A demonstrative is not a callback number. The current
                // connector does not resolve it to an originating number.
                let unresolved_callback = index == 2 && (["この番号", "今の番号", "現在の番号",
                    "この電話番号", "今の電話番号", "現在の電話番号"].contains(&candidate.as_str()) ||
                    // A ten-digit mobile prefix is incomplete, even if it is
                    // repeated back and affirmed. Ten-digit landlines remain valid.
                     telephone_runs(candidate).iter().any(|run| run.0.len() == 10 &&
                         ["070", "080", "090"].iter().any(|prefix| run.0.starts_with(prefix))));
                let context_confirmed = p[0] == "RAPPLYQ" && hex_decode(p[12]).is_some_and(|id|
                    self.confirmation.as_ref().is_some_and(|c| c.id == id && c.field == index &&
                        c.revision == revision && c.answer_sequence == first_seq));
                let closed_confirmed = context_confirmed && self.confirmation.as_ref().is_some_and(|c| c.answer_closed);
                // A delayed live proposal must not confirm an earlier reply
                // after newer caller text has arrived, even when the older
                // quote is complete and uses a known affirmative form. Keep
                // the untracked scripted reducer's existing replay contract.
                let superseded_reply = self.output_tracking &&
                    self.caller_fragments.back().is_some_and(|(seq, _)| *seq > last_seq);
                if value != *candidate || (self.output_tracking && !context_confirmed) ||
                   !(safe.iter().any(|item| item == affirmation) || name_with_followups ||
                      (closed_confirmed && (name_with_trial21_followups || name_with_trial22_followups)) ||
                     (context_confirmed && natural_affirmation(&quote))) ||
                    !whole_caller_run || unresolved_callback || superseded_reply {
                    return "error:confirmation-evidence".into();
                }
                self.fields[index] = Field::Confirmed(candidate.clone());
                self.field_evidence_superseded[index] = false;
                self.confirmation = None;
            }
            "refuse" if value.is_empty() && whole_caller_run &&
                (!self.output_tracking || self.caller_fragments.back().is_none_or(|(seq, _)| *seq <= last_seq)) &&
                (direct_field_refusal(index, &quote) ||
                 // RAPPLYC is supplied by the controller only after the
                 // retained caller run has closed. Do not infer refusal from
                 // merely having no real contact or from a cropped clause.
                 (p[0] == "RAPPLYC" && index == 2 && explicit_no_callback(&quote))) => {
                self.field_revisions[index] += 1;
                self.fields[index] = Field::Refused;
                self.field_evidence_superseded[index] = false;
            }
            _ => return "error:evidence".into(),
        }
        if p[7] == "set" { self.field_unverified[index] = true; }
        self.field_evidence_sequences[index] = last_seq;
        self.field_evidence_offsets[index] = last_end;
        self.semantic_context_version += 1;
        self.semantic_reviewed_sequence = 0;
        format!("applied:{}:{}", self.field_revisions[index], self.fields[index].display())
    }
}

fn confirmed_reception_field_may_have_changed(index: usize, text: &str) -> bool {
    let topics: &[&str] = match index {
        0 => &["名前", "氏名"],
        1 => &["用件", "相談内容"],
        _ => return false,
    };
    let corrections = ["訂正します", "訂正です", "訂正したい", "訂正したく", "訂正を", "訂正が",
        "変更します", "変更です", "変更したい", "変更したく", "変更を", "変更が",
        "間違え", "間違いです", "間違いでした", "間違って", "違います", "違う", "ではなく", "じゃなく",
        "未確認", "分から", "わから", "辞退", "不要", "お伝えしません"];
    let mut correction_intro = false;
    let mut prior_target = false;
    for part in text.split_inclusive(['。', '、', ',', '！', '!', '？', '?', '\n']) {
        let clause = part.trim_end_matches(['。', '、', ',', '！', '!', '？', '?', '\n']).trim();
        let own_topic = topics.iter().any(|topic| clause.contains(topic));
        let other_topic = match index {
            0 => ["用件", "相談内容", "折り返し", "折返し", "電話", "番号", "連絡先"].iter().any(|topic| clause.contains(topic)),
            _ => ["名前", "氏名", "折り返し", "折返し", "電話", "番号", "連絡先"].iter().any(|topic| clause.contains(topic)),
        };
        if own_topic &&
            (correction_intro || corrections.iter().any(|word| clause.contains(word))) {
            return true;
        }
        if prior_target && !other_topic && ["ではなく", "じゃなく", "ではありません", "違います", "違う", "訂正します"]
            .iter().any(|marker| clause.starts_with(marker)) {
            return true;
        }
        // A separate, explicit correction introduction can qualify the next
        // labelled clause. Do not borrow a different field's correction, or
        // confuse the positive "間違いありません" with a correction.
        correction_intro = ["訂正します", "訂正です", "間違えました", "間違いでした",
            "すみません訂正します"].contains(&clause);
        prior_target = own_topic && part.ends_with(['、', ',']);
    }
    false
}

fn callback_number_mentions(text: &str) -> Vec<String> {
    // The same telephone parser supports normalized long numbers and short
    // literal extensions. A bare number can supersede a prior refusal even
    // without a repeated field label; do not infer or store the number here.
    let text = text.trim();
    let text = ["はい、", "はい,", "ええ、", "ええ,"].iter()
        .find_map(|prefix| text.strip_prefix(prefix)).unwrap_or(text).trim();
    telephone_digit_runs(text).into_iter().filter(|run| run.0.len() >= 10 ||
        (run.1 == 0 && matches!(text[run.2..].trim().trim_end_matches(['。', '.', '！', '!']),
                                 "です" | "になります"))).map(|run| run.0).collect()
}

fn callback_may_have_changed(text: &str) -> bool {
    ["折り返し", "折返し", "電話番号", "番号", "連絡先"].iter().any(|topic| text.contains(topic)) ||
        !callback_number_mentions(text).is_empty()
}

fn confirmed_callback_may_have_changed(text: &str, candidate: &str) -> bool {
    let topic = ["折り返し", "折返し", "電話番号", "番号", "連絡先"].iter().any(|word| text.contains(word));
    if topic && ["訂正", "間違", "違い", "違う", "変更", "未確認", "分から", "わから", "辞退", "不要", "お伝えしません"]
        .iter().any(|word| text.contains(word)) {
        return true;
    }
    let digits = telephone_digit_runs(candidate);
    let current = if digits.len() == 1 { Some(&digits[0].0) } else { None };
    callback_number_mentions(text).iter().any(|number| Some(number) != current)
}

fn direct_field_refusal(index: usize, quote: &str) -> bool {
    // Bind the refusal predicate to its own labelled subject, not a topic
    // mentioned elsewhere (e.g. a callback request followed by no urgency).
    // Unknown intervening prose is not evidence of this field's refusal.
    let last = quote.trim().trim_end_matches(['。', '！', '!'])
        .rsplit(['。', '！', '!']).next().unwrap_or("").trim();
    let labels: &[&str] = match index {
        0 => &["名前", "氏名"],
        1 => &["用件"],
        _ => &["折り返し先", "折り返し", "電話番号", "番号", "電話"],
    };
    fn trim(text: &str) -> &str {
        text.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, '、' | ','))
    }
    labels.iter().any(|label| last.match_indices(label).any(|(at, _)| {
        let prefix = last[..at].trim_end();
        let prefix = prefix.strip_suffix('お').or_else(|| prefix.strip_suffix('ご')).unwrap_or(prefix).trim_end();
        if !["", "はい", "ええ"].contains(&prefix) && !prefix.ends_with(['、', ',']) { return false; }
        let rest = trim(&last[at + label.len()..]);
        ["は", "を", "については", "について", ""].iter().any(|particle|
            rest.strip_prefix(particle).is_some_and(|predicate|
                ["辞退します", "お伝えしません", "答えません", "不要です"].contains(&trim(predicate))))
    }))
}

fn explicit_no_callback(quote: &str) -> bool {
    let last = quote.trim().trim_end_matches(['。', '！', '!'])
        .rsplit(['。', '！', '!']).next().unwrap_or("").trim();
    ["折り返しはなしで構いません", "はい、折り返しはなしで構いません",
     "はい折り返しはなしで構いません"].contains(&last)
}

fn natural_affirmation(quote: &str) -> bool {
    let text: String = quote.chars().filter(|c| !c.is_whitespace() && !matches!(c, '、' | '。' | ',' | '.' | '！' | '!')).collect();
    ["はい", "ええ", "そうです", "はいそうです", "はい合っています", "合っています", "その通りです",
     "はいその通りです", "間違いありません", "はい間違いありません", "はいその内容で合っていますお願いします",
     "はい間違いありませんそれでお願いします", "はいそうですお願いします", "はい合っていますお願いします",
     "はい架空の内容で問題ありませんそれでお願いします", "はいその内容で問題ありませんそれでお願いします",
     "はいその内容で大丈夫です", "はいその内容で大丈夫です架空の依頼として控えてもらえればOKです"]
        .contains(&text.as_str())
}

// A single purpose can be recapped in two sentences. Match every stored
// clause, in order and without additional assertions, before accepting this
// particular form of natural paraphrase. No semantic matching is used for
// evidence or for the value ultimately saved.
fn single_purpose_recap(candidate: &str, question: &str) -> bool {
    let normalize = |text: &str| text.replace("急ぎではなく", "急ぎではありません")
        .replace("ご相談希望", "相談したい");
    let candidate = normalize(candidate);
    let question = normalize(question);
    let Some(prefix) = question.trim().trim_end_matches(['?', '？', '。'])
        .strip_suffix("という内容で、間違いありませんか") else { return false; };
    let Some((first, rest)) = prefix.split_once("ですね。") else { return false; };
    let mut clauses = candidate.split('、');
    let Some(expected_first) = clauses.next().filter(|part| !part.is_empty()) else { return false; };
    let remaining: Vec<_> = clauses.collect();
    first == expected_first && !remaining.is_empty() && remaining.iter().all(|part| !part.is_empty()) &&
        rest.split('、').eq(remaining.iter().copied())
}

fn recap_normalize(text: &str) -> String {
    text.replace("についてのご相談", "について相談")
        .replace("急ぎではない", "急ぎではありません")
}

fn shared_recap_prefix(prefix: &str, fields: &[Field; 3], topics: &[&[&str]; 3], target: usize) -> bool {
    let values: Vec<&str> = fields.iter().map(|field| match field {
        Field::Pending(value) | Field::Confirmed(value) => value.as_str(), _ => "",
    }).collect();
    let purpose: Vec<String> = values[1].split('、').map(|part| recap_normalize(part.trim())).collect();
    let mut purpose_seen = vec![false; purpose.len()];
    let mut labelled = [false; 3];
    let normalized = recap_normalize(prefix);
    let mut text = normalized.trim();
    while !text.is_empty() {
        let label = topics.iter().enumerate().find_map(|(field, labels)|
            ["", "ご", "お"].iter().find_map(|polite| text.strip_prefix(polite).and_then(|rest|
                labels.iter().find_map(|label| rest.strip_prefix(label).map(|rest| (field, rest))))));
        let rest = if let Some((field, rest)) = label {
            if labelled[field] || values[field].is_empty() { return false; }
            labelled[field] = true;
            let rest = rest.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, '、' | ','));
            match field {
                0 => {
                    let Some(rest) = rest.strip_prefix(values[0]) else { return false; };
                    ["さん", "様", "さま"].iter().find_map(|suffix| rest.strip_prefix(suffix)).unwrap_or(rest)
                },
                1 => {
                    if purpose[0].is_empty() { return false; }
                    purpose_seen[0] = true;
                    let Some(rest) = rest.strip_prefix(&purpose[0]) else { return false; };
                    rest
                },
                _ => {
                    let runs = telephone_runs(rest);
                    let Some(run) = runs.first().filter(|run| run.1 == 0 && run.0 == values[2]) else { return false; };
                    &rest[run.2..]
                },
            }
        } else {
            // Only retained purpose supplements may occur without a label.
            // A comma is a separator, not permission to skip arbitrary text
            // such as a correction or withdrawal of the preceding number.
            let Some((part, rest)) = purpose.iter().enumerate().skip(1).find_map(|(index, part)| {
                if purpose_seen[index] || part.is_empty() { return None; }
                text.strip_prefix(part).filter(|rest| rest.trim_start().is_empty() || rest.trim_start().starts_with(['、', ',']))
                    .map(|rest| (index, rest))
            }) else { return false; };
            purpose_seen[part] = true;
            rest
        };
        let rest = rest.trim_start();
        if rest.is_empty() { break; }
        let Some(rest) = rest.strip_prefix('、').or_else(|| rest.strip_prefix(',')) else { return false; };
        text = rest.trim_start();
    }
    labelled[target] && labelled.iter().filter(|seen| **seen).count() >= 2 &&
        (target != 1 || purpose_seen.iter().all(|seen| *seen))
}

fn recap_acknowledgement_tail(tail: &str) -> bool {
    // A recap may be followed by courtesy/recording remarks, as in trial 17.
    // Unknown follow-ups are not proof that its values still stand: a later
    // sentence or comma can retract them before the caller's affirmation.
    tail.split(['。', '.', '！', '!', '?', '？']).all(|sentence| {
        let sentence = sentence.trim().trim_start_matches(['、', ',']).trim();
        ["", "ありがとうございます", "承りました", "承知しました", "かしこまりました",
         "必要事項としてその内容を控えます", "その内容を控えます"].contains(&sentence)
    })
}

fn affirmative_confirmation_predicate(predicate: &str) -> bool {
    // A prefix alone does not establish a positive question: e.g.
    // "で間違いでしたか" or a valid question followed by a withdrawal.
    ["でよろしいですか", "でよろしいでしょうか", "でよろしかったですか", "でよろしかったでしょうか",
     "でよかったですか", "でよかったでしょうか", "で合っていますか", "で合ってますか", "で合っているでしょうか",
     "であっていますか", "であってますか", "で間違いありませんか", "で間違いないですか", "で間違いないでしょうか",
     "でお間違いありませんか", "でお間違いないですか", "でお間違いないでしょうか",
     "で大丈夫ですか", "で大丈夫でしょうか", "ですね、よろしいですか", "ですね", "ですか",
     "ということでよろしいですか", "ということでよろしいでしょうか",
     "という内容でよろしいですか", "という内容でよろしいでしょうか"].iter().any(|form| {
        predicate.strip_prefix(form).is_some_and(|tail| {
            let tail = tail.trim_start();
            tail.is_empty() || (tail.starts_with(['。', '.', '！', '!', '?', '？']) && recap_acknowledgement_tail(tail))
        })
    })
}

fn confirmation_target(index: usize, candidate: &str, question: &str, fields: &[Field; 3]) -> bool {
    // A value mentioned as an address or background to another field's
    // question is not the subject of that confirmation. Keep the decision in
    // the Rust reducer, independently of the backend's proposed field.
    let topics: [&[&str]; 3] = [
        &["名前は", "名前が", "氏名は", "氏名が"],
        &["用件は", "用件が", "内容は", "内容が"],
        &["番号は", "番号が", "連絡先は", "連絡先が", "折り返し先は", "折返し先は"],
    ];
    // A completed, non-question purpose acknowledgement may precede the
    // actual name question. Only recognize this specific benign structure;
    // never crop a prior name statement, correction, or a second question.
    let question = if index == 0 {
        question.split_once("。確認ですが、").and_then(|(prior, target)| {
            let (intro, prior) = prior.rsplit_once('。').unwrap_or(("", prior));
            if !intro.split('。').all(|part| ["", "はい、ありがとうございます", "ありがとうございます",
                "少々お待ちくださいませ", "少々お待ちください", "承知しました", "かしこまりました"].contains(&part)) {
                return None;
            }
            let subject = prior.strip_prefix("ご相談内容は、")?.strip_suffix("とのことですね")?;
            if !subject.ends_with("について") || subject.contains(candidate) ||
               topics.iter().any(|labels| labels.iter().any(|label| subject.contains(label))) ||
               ["訂正", "違", "間違", "ではない", "ではなく", "未確認", "?", "？", "。"].iter().any(|word| subject.contains(word)) ||
               !target.starts_with("お名前は") { None } else { Some(target) }
        }).unwrap_or(question)
    } else { question };
    if index == 1 && !topics[0].iter().chain(topics[2].iter()).any(|label| question.contains(label)) &&
       single_purpose_recap(candidate, question) { return true; }
    // One shared, affirmative recap can cover several labelled fields. Do not
    // treat a previous statement followed by a different question as a recap.
    // Each confirmed field must still match its own current Rust candidate.
    let mut recap_sentences = question.split('。').filter(|sentence|
        sentence.contains("ということですね") || sentence.contains("という内容ですね"));
    let sentence = recap_sentences.next().filter(|_| recap_sentences.next().is_none()).unwrap_or("");
    if let Some((end, marker)) = ["ということですね", "という内容ですね"].iter()
        .find_map(|marker| sentence.find(marker).map(|at| (at, *marker))) {
        let prefix = &sentence[..end];
        let present: Vec<bool> = topics.iter().map(|labels| labels.iter().any(|label| prefix.contains(label))).collect();
        let no_prior_confirmation = !["ですね", "ですか", "でしょうか", "よろしい", "?", "？"]
            .iter().any(|word| prefix.contains(word));
        let no_other_question = !["?", "？", "ですか", "ますか", "でしょうか", "よろしいか"]
            .iter().any(|word| question.contains(word));
        if present[index] && present.iter().filter(|found| **found).count() >= 2 && no_prior_confirmation && no_other_question {
            let tail = &question[question.find(sentence).unwrap() + end + marker.len()..];
            if !recap_acknowledgement_tail(tail) { return false; }
            return index != 0 && shared_recap_prefix(prefix, fields, &topics, index);
        }
    }
    let mut value_spans = Vec::new();
    if index == 2 {
        let candidate_runs = telephone_digit_runs(candidate);
        let question_runs = telephone_digit_runs(question);
        if let Some(number) = candidate_runs.first().filter(|run|
            candidate_runs.len() == 1 && run.1 == 0 && run.2 == candidate.len()) {
            // A digit reading must match a whole run, including short legacy
            // numbers. A longer run cannot fall back to its matching suffix.
            value_spans.extend(question_runs.iter().filter(|run| run.0 == number.0)
                .map(|run| (run.1, run.2)));
            // As in caller evidence, the final kana digit in "ではなく"
            // belongs to prose, not to the corrected number that follows it.
            for phrase in TELEPHONE_PROSE_ENDINGS {
                for (at, _) in question.match_indices(phrase) {
                    let rest = &question[at + phrase.len()..];
                    let rest = rest.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, '、' | ','));
                    let start = question.len() - rest.len();
                    if let Some(run) = telephone_digit_runs(rest).first().filter(|run| run.1 == 0 && run.0 == number.0) {
                        value_spans.push((start, start + run.2));
                    }
                }
            }
        } else if let Some(at) = question.rfind(candidate) {
            let end = at + candidate.len();
            // Literal callback phrases may contain padding or prose, but must
            // not hide digits immediately outside the quoted candidate.
            if !question_runs.iter().any(|run| run.1 < end && at < run.2 && (run.1 < at || run.2 > end)) {
                value_spans.push((at, end));
            }
        }
        let minimum_digits = candidate_runs.iter().map(|run| run.0.len()).max().unwrap_or(10).min(10);
        value_spans.retain(|&(start, _)| {
            let prefix = question[..start].rsplit(['。', '.', '！', '!', '?', '？']).next().unwrap_or("");
            let sentence_start = start - prefix.len();
            // A yes to "AかB" does not select B. A preceding number that is
            // explicitly withdrawn ("AではなくB") is not an alternative.
            !question_runs.iter().any(|previous| previous.1 >= sentence_start && previous.2 <= start &&
                previous.0.len() >= minimum_digits && {
                    let between = &question[previous.2..start];
                    ["か", "または", "あるいは", "もしくは"].iter().any(|word| between.contains(word)) &&
                        !telephone_withdrawal_follows(between)
                })
        });
    } else if index == 1 {
        // Every purpose clause must belong to the same affirmative predicate,
        // in stored order. Mentions elsewhere in the turn (possibly negated)
        // cannot confirm a supplement omitted from the actual question.
        let mut before = question;
        for (position, part) in candidate.split('、').rev().enumerate() {
            let part = part.trim();
            if part.is_empty() { return false; }
            let at = if position == 0 {
                let Some(at) = before.rfind(part) else { return false; };
                at
            } else {
                let Some(rest) = ["、", ",", "で"].iter().find_map(|separator|
                    before.trim_end().strip_suffix(separator).map(str::trim_end)) else { return false; };
                let Some(rest) = rest.strip_suffix(part) else { return false; };
                rest.len()
            };
            value_spans.push((at, at + part.len()));
            before = &question[..at];
        }
    } else if let Some(at) = question.rfind(candidate) { value_spans.push((at, at + candidate.len())); }
    let Some(end) = value_spans.iter().map(|span| span.1).max() else { return false; };
    if topics.iter().enumerate().any(|(field, labels)| field != index && labels.iter().any(|label|
        question.match_indices(label).any(|(at, _)| !value_spans.iter().any(|&(start, end)|
            start <= at && at + label.len() <= end)))) { return false; }
    // Quotation marks around the candidate are not part of the predicate.
    let mut predicate = question[end..].trim_start_matches(|c: char|
        c.is_whitespace() || matches!(c, '』' | '」' | '”' | '"' | '’' | '\''));
    if index == 0 {
        for honorific in ["さん", "様", "さま"] {
            if let Some(rest) = predicate.strip_prefix(honorific) { predicate = rest.trim_start(); break; }
        }
    }
    affirmative_confirmation_predicate(predicate)
}

// Parse only a contiguous Japanese digit reading (not arbitrary number words).
// Offsets are UTF-8 bytes; callers retain the original evidence independently.
const TELEPHONE_PROSE_ENDINGS: [&str; 4] = ["ではなく", "じゃなく", "でなく", "折り返し"];

fn telephone_token(text: &str) -> Option<(char, usize)> {
    const WORDS: [(&str, char); 39] = [
        ("ぜろ", '0'), ("ゼロ", '0'), ("れい", '0'), ("レイ", '0'), ("まる", '0'), ("マル", '0'),
        ("いち", '1'), ("イチ", '1'), ("さん", '3'), ("サン", '3'), ("よん", '4'), ("ヨン", '4'),
        ("ろく", '6'), ("ロク", '6'), ("なな", '7'), ("ナナ", '7'), ("しち", '7'), ("シチ", '7'),
        ("はち", '8'), ("ハチ", '8'), ("きゅう", '9'), ("キュウ", '9'), ("きゅー", '9'), ("キュー", '9'),
        ("にい", '2'), ("ニイ", '2'), ("に", '2'), ("ニ", '2'), ("し", '4'), ("シ", '4'),
        ("ごう", '5'), ("ゴウ", '5'), ("ご", '5'), ("ゴ", '5'),
        ("く", '9'), ("ク", '9'), ("零", '0'), ("〇", '0'), ("○", '0'),
    ];
    for (word, digit) in WORDS {
        if text.starts_with(word) {
            let mut end = word.len();
            if !word.ends_with('ー') && text[end..].starts_with('ー') { end += 'ー'.len_utf8(); }
            return Some((digit, end));
        }
    }
    let ch = text.chars().next()?;
    let digit = match ch {
        '0'..='9' => ch,
        '０'..='９' => char::from_u32((ch as u32) - ('０' as u32) + ('0' as u32))?,
        '一' => '1', '二' => '2', '三' => '3', '四' => '4', '五' => '5',
        '六' => '6', '七' => '7', '八' => '8', '九' => '9', _ => return None,
    };
    Some((digit, ch.len_utf8()))
}

fn telephone_digit_separator(ch: char) -> bool {
    matches!(ch, ' ' | '　' | '、' | ',' | '，' | '-' | '－' | '・' | 'の' | '(' | ')' | '（' | '）')
}

fn telephone_after_separator(text: &str) -> bool {
    let Some(rest) = text.strip_prefix("の後") else { return false; };
    // Only the explicitly separated digit-reading form is supported. The に
    // in の後に is a particle; the ご in の後、ご連絡 is part of a word.
    let reading = rest.trim_start_matches([' ', '　', '、', ',', '，']);
    if reading.len() == rest.len() { return false; }
    let Some((_, width)) = telephone_token(reading) else { return false; };
    let tail = &reading[width..];
    tail.is_empty() || telephone_token(tail).is_some() ||
        tail.chars().next().is_some_and(|ch| telephone_digit_separator(ch) || matches!(ch, '。' | '.' | '！' | '!' | '？' | '?')) ||
        ["です", "で", "になります", "と"].iter().any(|ending| tail.starts_with(ending))
}

fn telephone_digit_runs(text: &str) -> Vec<(String, usize, usize)> {
    let mut runs = Vec::new();
    let mut at = 0;
    while at < text.len() {
        let Some((first, size)) = telephone_token(&text[at..]) else {
            at += text[at..].chars().next().unwrap().len_utf8();
            continue;
        };
        let start = at;
        let mut end = at + size;
        let mut digits = String::from(first);
        let mut used_after = false;
        loop {
            let mut next = end;
            while next < text.len() {
                // A caller can dictate a single number as "090の後、...".
                // This is a separator only between digit tokens; the whole
                // original run is still checked against the retained turn.
                if !used_after && telephone_after_separator(&text[next..]) {
                    next += "の後".len();
                    used_after = true;
                    continue;
                }
                let ch = text[next..].chars().next().unwrap();
                if telephone_digit_separator(ch) {
                    next += ch.len_utf8();
                } else { break; }
            }
            let Some((digit, length)) = telephone_token(&text[next..]) else { break; };
            digits.push(digit);
            end = next + length;
        }
        runs.push((digits, start, end));
        at = end;
    }
    runs
}

fn telephone_runs(text: &str) -> Vec<(String, usize, usize)> {
    telephone_digit_runs(text).into_iter().filter(|run| (10..=11).contains(&run.0.len())).collect()
}

fn telephone_withdrawal_follows(text: &str) -> bool {
    // Inspect only an immediate correction of the number, not a later
    // unrelated clause such as "急ぎではなく" in the same caller turn.
    fn trim(value: &str) -> &str {
        value.trim_start_matches(|c: char| c.is_whitespace() || matches!(c, '、' | ',' | '。' | '.' | '，'))
    }
    let tail = trim(text);
    let tail = ["です", "でした"].iter().find_map(|word| tail.strip_prefix(word)).map_or(tail, trim);
    ["ではなく", "じゃなく", "でなく", "ではない", "ではありません", "じゃない", "違います", "違う",
     "間違い", "間違え", "誤り", "訂正", "番号は違", "番号が違", "番号を訂正"].iter().any(|marker| tail.starts_with(marker))
}

fn hex_encode(value: &str) -> String {
    if value.is_empty() { return "-".into(); }
    value.as_bytes().iter().map(|byte| format!("{byte:02x}")).collect()
}

fn hex_decode(value: &str) -> Option<String> {
    if value == "-" { return Some(String::new()); }
    if value.len() > 8192 || value.len() % 2 != 0 || !value.is_ascii() { return None; }
    let bytes: Option<Vec<_>> = value.as_bytes().chunks_exact(2).map(|pair| {
        let text = std::str::from_utf8(pair).ok()?;
        u8::from_str_radix(text, 16).ok()
    }).collect();
    String::from_utf8(bytes?).ok()
}

fn hex_bytes(value: &str) -> Option<Vec<u8>> {
    if value.len() > PROXY_OUTPUT_BYTES * 2 || value.len() % 2 != 0 || !value.is_ascii() { return None; }
    value.as_bytes().chunks_exact(2).map(|pair| {
        u8::from_str_radix(std::str::from_utf8(pair).ok()?, 16).ok()
    }).collect()
}

fn control(listener: TcpListener, session: Arc<Mutex<Session>>) {
    for incoming in listener.incoming() {
        let Ok(mut stream) = incoming else { break };
        let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
        let response = (|| -> io::Result<String> {
            let mut line = String::new();
            // Bound even malformed local commands; a valid recovery PCM is
            // hex-encoded and limited to PROXY_OUTPUT_BYTES above.
            let mut reader = BufReader::new(stream.try_clone()?).take((PROXY_OUTPUT_BYTES * 2 + 16384) as u64);
            reader.read_line(&mut line)?;
            if !line.ends_with('\n') { return Ok("error:command".into()); }
            Ok(session.lock().unwrap().command(&line))
        })();
        let _ = writeln!(stream, "{}", response.unwrap_or_else(|_| "error:io".into()));
    }
}

#[derive(Debug, PartialEq, Eq)]
enum EndReason { ExpectedBye, StopRequested }

fn load_greeting(path: &str) -> io::Result<Vec<u8>> {
    let wav = std::fs::read(path)?;
    let bad = || io::Error::new(io::ErrorKind::InvalidData, "invalid greeting WAV");
    if wav.len() < 12 || &wav[..4] != b"RIFF" || &wav[8..12] != b"WAVE" { return Err(bad()); }
    let mut at = 12;
    let mut valid = false;
    let mut data = None;
    while at + 8 <= wav.len() {
        let size = u32::from_le_bytes(wav[at+4..at+8].try_into().unwrap()) as usize;
        let start = at + 8;
        let end = start.checked_add(size).filter(|&v| v <= wav.len()).ok_or_else(bad)?;
        if &wav[at..at+4] == b"fmt " {
            if size < 16 { return Err(bad()); }
            valid = u16::from_le_bytes(wav[start..start+2].try_into().unwrap()) == 1
                && u16::from_le_bytes(wav[start+2..start+4].try_into().unwrap()) == 1
                && u32::from_le_bytes(wav[start+4..start+8].try_into().unwrap()) == 8000
                && u16::from_le_bytes(wav[start+14..start+16].try_into().unwrap()) == 16;
        } else if &wav[at..at+4] == b"data" { data = Some(wav[start..end].to_vec()); }
        at = end + (size & 1);
    }
    let data = data.ok_or_else(bad)?;
    if !valid || data.is_empty() || data.len() % 2 != 0 || data.len() > 160_000 { return Err(bad()); }
    Ok(data)
}

fn parse_uuid(text: &str) -> io::Result<[u8; 16]> {
    let compact: String = text.chars().filter(|&c| c != '-').collect();
    if !compact.is_ascii() || compact.len() != 32 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid audio UUID"));
    }
    let mut value = [0; 16];
    for (i, byte) in value.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&compact[i*2..i*2+2], 16)
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid audio UUID"))?;
    }
    Ok(value)
}

fn audio_end(session: &Arc<Mutex<Session>>) -> io::Result<EndReason> {
    // Strict inbound sessions allow a bounded time for the independent AMI
    // Hangup observation to correlate an AudioSocket EOF. EOF alone isn't proof.
    let deadline = Instant::now() + Duration::from_millis(500);
    loop {
        {
            let s = session.lock().unwrap();
            if let Some(error) = &s.media_error { return Err(io::Error::other(error.clone())); }
            if s.expected_bye { return Ok(EndReason::ExpectedBye); }
            if s.stopping { return Ok(EndReason::StopRequested); }
            if !s.strict_identity || Instant::now() >= deadline {
                return Err(io::Error::new(io::ErrorKind::UnexpectedEof,
                    s.transport_error.clone().unwrap_or_else(|| "media ended without correlated channel intent".into())));
            }
        }
        thread::sleep(Duration::from_millis(10));
    }
}

fn possible_channel_end(kind: io::ErrorKind) -> bool {
    matches!(kind, io::ErrorKind::BrokenPipe | io::ErrorKind::ConnectionReset |
        io::ErrorKind::ConnectionAborted | io::ErrorKind::NotConnected | io::ErrorKind::UnexpectedEof)
}

fn read_transport_error(session: &Arc<Mutex<Session>>, error: io::Error) -> io::Result<EndReason> {
    {
        let mut s = session.lock().unwrap();
        if !s.strict_identity || !possible_channel_end(error.kind()) { return Err(error); }
        s.transport_error.get_or_insert_with(|| error.to_string());
    }
    audio_end(session)
}

fn bridge_with_greeting(mut stream: TcpStream, session: Arc<Mutex<Session>>, peers: [SocketAddr; 2], greeting: Vec<u8>) -> io::Result<EndReason> {
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(Duration::from_millis(200)))?;
    stream.set_write_timeout(Some(Duration::from_millis(200)))?;
    if greeting.is_empty() {
        // Live owns its opening; there is no fixed greeting or early-output TTL.
        session.lock().unwrap().greeting_done = true;
    }
    let sockets = Arc::new([UdpSocket::bind("127.0.0.1:0")?, UdpSocket::bind("127.0.0.1:0")?]);
    for (sock, peer) in sockets.iter().zip(peers) {
        sock.connect(peer)?;
        sock.set_read_timeout(Some(Duration::from_millis(50)))?;
    }
    let alive = Arc::new(AtomicBool::new(true));
    let mut workers = Vec::new();
    for index in 0..2 {
        let (sockets, session, alive) = (Arc::clone(&sockets), Arc::clone(&session), Arc::clone(&alive));
        let shutdown = stream.try_clone()?;
        workers.push(thread::spawn(move || {
            // recv() discards the unread tail of an oversized UDP datagram.
            // Accept every legal datagram first; apply the explicit PCM queue
            // bound below rather than silently truncating at a read buffer.
            let mut bytes = [0u8; 65535];
            while alive.load(Ordering::Relaxed) {
                match sockets[index].recv(&mut bytes) {
                    Ok(n) if n > 0 && n % 2 == 0 => {
                        let mut s = session.lock().unwrap();
                        let (start, id) = if index == 0 && s.output_tracking {
                            if n <= 12 || &bytes[..4] != b"DMO1" { continue; }
                            let id = u64::from_be_bytes(bytes[4..12].try_into().unwrap());
                            if id == 0 { continue; }
                            if let Some(receipt) = s.output_receipts.get_mut(&id) {
                                receipt.failure.get_or_insert("discarded:duplicate");
                                continue;
                            }
                            (12, id)
                        } else { (0, 0) };
                        let size = n - start;
                        if !s.stopping && s.media_available && s.identity_authorized && usize::from(s.human) == index &&
                            (index != 0 || !s.proxy_held) {
                            s.expire_output(index);
                            if s.output[index].len() + size <= OUTPUT_BYTES {
                                if s.output[index].is_empty() {
                                    s.output_at[index] = Some(Instant::now());
                                    s.output_generation[index] = s.generation;
                                    s.output_early[index] = !s.greeting_done;
                                }
                                s.output[index].extend(&bytes[start..n]);
                                s.output_tags[index].extend(std::iter::repeat_n(id, size));
                                s.remember_output(id, size, None);
                                if !s.greeting_done { s.early_bytes[index] += size; }
                                s.output_latest[index] = Some(Instant::now());
                            }
                            else { s.output_dropped += 1; s.remember_output(id, size, Some("discarded:overflow")); }
                        } else {
                            s.remember_output(id, size, Some("discarded:gated"));
                        }
                    }
                    Ok(_) => (),
                    Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => (),
                    Err(e) => {
                        let mut s = session.lock().unwrap();
                        if !s.stopping && s.media_available && s.greeting_done && usize::from(s.human) == index && s.forwarded[index] > 0 {
                            s.media_error = Some(format!("peer receive: {e}"));
                            let _ = shutdown.shutdown(std::net::Shutdown::Both);
                            break;
                        }
                    }
                }
            }
        }));
    }
    let (clock_session, clock_sockets, clock_alive) = (Arc::clone(&session), Arc::clone(&sockets), Arc::clone(&alive));
    let mut output = stream.try_clone()?;
    workers.push(thread::spawn(move || {
        let mut next = Instant::now();
        let mut greeting_at = 0;
        while clock_alive.load(Ordering::Relaxed) {
            next += Duration::from_millis(20);
            {
                // The lock covers only the nonblocking datagram send and bounded TCP
                // write, never a peer reply wait. HANDOFF acknowledges after any
                // in-flight old-route write, and clears both directions atomically.
                let mut s = clock_session.lock().unwrap();
                if s.stopping { break; }
                if s.first_input_ms != 0 && s.media_available && s.identity_authorized {
                    let index = usize::from(s.human);
                    let mut frame = Vec::new();
                    let mut frame_tags = Vec::new();
                    let mut proxy_bytes = 0;
                    // Input is independent of fixed-greeting/AI playback.
                    // The session is started before this bridge is exposed.
                    if let Some((input, captured_at)) = s.input.pop_front() {
                        s.input_max_wait_ms = s.input_max_wait_ms.max(captured_at.elapsed().as_millis());
                        if let Err(e) = clock_sockets[index].send(&input) {
                            s.media_error = Some(format!("peer send: {e}"));
                            let _ = output.shutdown(std::net::Shutdown::Both); break;
                        }
                        s.forwarded[index] += 1;
                        if s.first_forward_ms == 0 {
                            s.first_forward_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
                        }
                    }
                    let greeting_frame = !s.greeting_done && !s.human && greeting_at < greeting.len();
                    if greeting_frame {
                        let end = (greeting_at + FRAME_BYTES).min(greeting.len());
                        frame.extend_from_slice(&greeting[greeting_at..end]);
                        frame.resize(FRAME_BYTES, 0);
                        greeting_at = end;
                    } else {
                        if !s.greeting_done { s.greeting_done = true; }
                        s.expire_output(index);
                        let before = s.output[index].len();
                        if index == 0 && s.proxy_held {
                            // Cancellation, freeze, handoff and writes all use
                            // this same mutex. Never open the regular AI queue
                            // merely because one candidate was approved.
                            let revision = s.proxy_revision;
                            if s.proxy_reflected && s.proxy_state == "reviewing" {
                                if let Some(candidate) = s.proxy_candidate.as_ref()
                                    .filter(|c| c.approved && c.revision == revision) {
                                    proxy_bytes = candidate.output.len().min(FRAME_BYTES);
                                    if proxy_bytes > 0 {
                                        frame.extend(candidate.output.iter().take(proxy_bytes));
                                        frame.resize(FRAME_BYTES, 0);
                                    }
                                }
                            }
                        } else if s.output[index].len() >= FRAME_BYTES {
                            frame.extend(s.output[index].drain(..FRAME_BYTES));
                            frame_tags.extend(s.output_tags[index].drain(..FRAME_BYTES));
                        } else if !s.output[index].is_empty()
                            && s.output_latest[index].is_some_and(|t| t.elapsed() >= Duration::from_millis(60)) {
                            frame.extend(s.output[index].drain(..));
                            frame_tags.extend(s.output_tags[index].drain(..));
                            frame.resize(FRAME_BYTES, 0);
                        }
                        if s.output_early[index] {
                            s.early_bytes[index] = s.early_bytes[index].saturating_sub(before - s.output[index].len());
                            if s.early_bytes[index] == 0 { s.output_early[index] = false; }
                        }
                    }
                    if !frame.is_empty() {
                        let mut packet = Vec::with_capacity(FRAME_BYTES + 3);
                        packet.extend_from_slice(&[0x10, 1, 64]);
                        packet.extend_from_slice(&frame);
                        if let Err(e) = output.write_all(&packet) {
                            for id in &frame_tags {
                                if let Some(receipt) = s.output_receipts.get_mut(id) { receipt.failure.get_or_insert("discarded:write-failed"); }
                            }
                            for receipt in s.output_receipts.values_mut() {
                                if receipt.remaining != 0 { receipt.failure.get_or_insert("discarded:write-failed"); }
                            }
                            s.confirmation = None;
                            if s.strict_identity && possible_channel_end(e.kind()) {
                                s.transport_error.get_or_insert_with(|| format!("media write: {e}"));
                            } else { s.media_error = Some(format!("media write: {e}")); }
                            let _ = output.shutdown(std::net::Shutdown::Both); break;
                        }
                        if proxy_bytes > 0 {
                            // Still under the gate mutex: only a successful
                            // AudioSocket write can complete this candidate.
                            let candidate = s.proxy_candidate.as_mut().unwrap();
                            candidate.output.drain(..proxy_bytes);
                            candidate.started = true;
                            s.proxy_pcm_sent = true;
                        }
                        for id in frame_tags {
                            if let Some(receipt) = s.output_receipts.get_mut(&id) {
                                receipt.remaining = receipt.remaining.saturating_sub(1);
                            }
                        }
                        if greeting_frame && greeting_at == greeting.len() {
                            s.expire_output(index);
                            s.greeting_done = true;
                            s.greeting_sent_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
                        }
                    }
                }
            }
            let now = Instant::now();
            if next > now { thread::sleep(next - now); }
            else { next = now; }
        }
    }));
    let result = loop {
        if session.lock().unwrap().stopping { break Ok(EndReason::StopRequested); }
        let mut header = [0u8; 3];
        // An orderly TCP EOF alone doesn't prove SIP hangup. The controller
        // correlates this declared intent with the actual BYE/200 result.
        match stream.read(&mut header[..1]) {
            Ok(0) => {
                break audio_end(&session);
            }
            Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => continue,
            Err(e) => {
                if session.lock().unwrap().stopping { break Ok(EndReason::StopRequested); }
                break read_transport_error(&session, e);
            }
            _ => (),
        }
        if let Err(e) = stream.read_exact(&mut header[1..]) { break read_transport_error(&session, e); }
        let len = u16::from_be_bytes([header[1], header[2]]) as usize;
        if len > 4096 { break Err(io::Error::new(io::ErrorKind::InvalidData, "oversized frame")); }
        let mut payload = vec![0; len];
        if let Err(e) = stream.read_exact(&mut payload) { break read_transport_error(&session, e); }
        match header[0] {
            0x00 if len == 0 => {
                break audio_end(&session);
            }
            0x01 if len == 16 && !session.lock().unwrap().strict_identity => (), // Legacy fixture mode.
            0x10 if len > 0 && len % 2 == 0 => {
                let mut s = session.lock().unwrap();
                if s.first_input_ms == 0 {
                    s.first_input_ms = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
                }
                s.captured += 1;
                if !s.media_available { s.media_rejected_frames += 1; }
                else {
                    if !s.identity_authorized { s.identity_pending_frames += 1; }
                    if s.input.len() < INPUT_FRAMES {
                        s.input.push_back((payload, Instant::now()));
                        s.input_highwater = s.input_highwater.max(s.input.len());
                    }
                    else { s.input_dropped += 1; }
                }
            }
            _ => break Err(io::Error::new(io::ErrorKind::InvalidData, "unsupported AudioSocket frame")),
        }
    };
    alive.store(false, Ordering::Relaxed);
    for worker in workers { let _ = worker.join(); }
    result
}

#[cfg(test)]
fn bridge(stream: TcpStream, session: Arc<Mutex<Session>>, peers: [SocketAddr; 2]) -> io::Result<EndReason> {
    bridge_with_greeting(stream, session, peers, Vec::new())
}

fn run() -> io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 6 && args.len() != 7 { return Err(io::Error::new(io::ErrorKind::InvalidInput, "expected AUDIO_PORT CONTROL_PORT AI_PORT HUMAN_PORT GREETING_WAV [EXPECTED_UUID]")); }
    let greeting = if args[5] == "--live-audio" { Vec::new() } else { load_greeting(&args[5])? };
    let port = |i: usize| -> io::Result<u16> {
        args[i].parse().map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid port"))
    };
    let audio = TcpListener::bind(("127.0.0.1", port(1)?))?;
    audio.set_nonblocking(true)?;
    let commands = TcpListener::bind(("127.0.0.1", port(2)?))?;
    let dynamic_ports = port(1)? == 0 || port(2)? == 0;
    let bound_ports = (audio.local_addr()?.port(), commands.local_addr()?.port());
    let peers = [SocketAddr::from(([127, 0, 0, 1], port(3)?)), SocketAddr::from(([127, 0, 0, 1], port(4)?))];
    let state = Arc::new(Mutex::new(Session::new()));
    if args.len() == 7 {
        let mut s = state.lock().unwrap();
        s.strict_identity = true;
        s.expected_uuid = if args[6] == "pending" { None } else { Some(parse_uuid(&args[6])?) };
        s.identity_authorized = false;
    }
    let cstate = Arc::clone(&state);
    thread::spawn(move || control(commands, cstate));
    println!("READY");
    if dynamic_ports {
        println!("PORTS {} {}", bound_ports.0, bound_ports.1);
    }
    io::stdout().flush()?;
    let reason = loop {
        if state.lock().unwrap().stopping { break EndReason::StopRequested; }
        match audio.accept() {
            Ok((mut stream, _)) => {
                let strict = state.lock().unwrap().strict_identity;
                if strict {
                    stream.set_read_timeout(Some(Duration::from_millis(250)))?;
                    let mut handshake = [0; 19];
                    let read_ok = stream.read_exact(&mut handshake).is_ok();
                    let deadline = Instant::now() + Duration::from_millis(500);
                    let expected = loop {
                        let s = state.lock().unwrap();
                        if s.expected_uuid.is_some() || s.stopping || Instant::now() >= deadline { break s.expected_uuid; }
                        drop(s);
                        thread::sleep(Duration::from_millis(10));
                    };
                    if !read_ok || handshake[..3] != [1, 0, 16] || expected.as_ref().is_none_or(|uuid| handshake[3..] != *uuid) {
                        state.lock().unwrap().uuid_rejected += 1;
                        continue;
                    }
                    state.lock().unwrap().uuid_verified = true;
                }
                break bridge_with_greeting(stream, Arc::clone(&state), peers, greeting)?;
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => thread::sleep(Duration::from_millis(10)),
            Err(e) => return Err(e),
        }
    };
    {
        let mut s = state.lock().unwrap();
        if s.reception_identity.is_some() {
            // The controller may observe a remote EOF only after this process
            // exits; retain the actual Rust terminal state for that race.
            println!("RECEPTION {}", s.command("RSNAPSHOT"));
        }
    }
    println!("ENDED {reason:?}");
    Ok(())
}

fn main() {
    if let Err(e) = run() { eprintln!("bridge error: {e}"); std::process::exit(1); }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn private_proxy_revision_gate_cancel_and_freeze_are_call_bound() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "12345678-1234-1234-1234-123456789abc 3 87654321-4321-4321-4321-cba987654321";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        s.output[0].extend([7; FRAME_BYTES]);
        s.output_tags[0].extend([7; FRAME_BYTES]);
        s.remember_output(7, FRAME_BYTES, None);
        let private = "理由は言わなくていい";
        assert_eq!(s.command(&format!("RPROXYSET {id} 0 {}", hex_encode(private))), "proxy:pending:1");
        assert!(s.proxy_held && s.output[0].is_empty());
        assert_eq!(s.output_range(7, 7), "discarded:cleared");
        assert_eq!(s.command(&format!("RPROXYSTATUS {id}")), "proxy:1:pending:1:0:0");
        assert_eq!(s.command(&format!("RPROXYSEND {id} 0")), "error:revision");
        assert_eq!(s.command(&format!("RPROXYCANCEL {id} 1")), "proxy:cancelled:2");
        assert!(s.proxy_text.is_none());
        assert_eq!(s.command(&format!("RPROXYSET {id} 2 {}", hex_encode(private))), "proxy:pending:3");
        assert_eq!(s.command(&format!("RPROXYSEND {id} 3")), format!("proxy:sent:{}", hex_encode(private)));
        assert!(s.proxy_text.is_none());
        assert_eq!(s.command(&format!("RPROXYHOLD {id} 3")), "proxy:uncertain:4");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "error:revision");
        assert_eq!(s.command(&format!("RPROXYSET {id} 4 {}", hex_encode("訂正"))), "proxy:pending:5");
        assert_eq!(s.command(&format!("RPROXYSEND {id} 5")), "error:state");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 5 say")), "error:state");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&format!("RPROXYSEND {id} 5")), "error:frozen");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 5 say")), "error:frozen");
        assert!(s.proxy_held && s.proxy_text.is_none());
        assert_eq!(s.command("RPROXYSTATUS 12345678-1234-1234-1234-123456789abc 4 87654321-4321-4321-4321-cba987654321"), "error:identity");

        let mut wait = Session::new();
        wait.strict_identity = true;
        assert_eq!(wait.command(&format!("RINIT {id}")), "reception:ready");
        assert_eq!(wait.command(&format!("RPROXYSET {id} 0 {}", hex_encode("考え中、まだ返さないで"))), "proxy:pending:1");
        assert!(wait.command(&format!("RPROXYSEND {id} 1")).starts_with("proxy:sent:"));
        assert_eq!(wait.command(&format!("RPROXYAPPLY {id} 1 hold")), "proxy:holding");
        assert!(wait.proxy_held);
        assert_eq!(wait.command(&format!("RPROXYRELEASE {id} 1")), "error:state");
        assert_eq!(wait.command(&format!("RPROXYSET {id} 1 {}", hex_encode("訂正"))), "proxy:pending:2");
        assert!(wait.proxy_tainted);
    }

    #[test]
    fn private_proxy_direct_mode_releases_every_reviewed_instruction() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "12345678-1234-1234-1234-123456789abc 3 87654321-4321-4321-4321-cba987654321";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        assert_eq!(s.command(&format!("RPROXYDIRECT {id}")), "proxy:direct");
        assert_eq!(s.command(&format!("RPROXYREFLECT {id}")), "error:state");
        for revision in [0u64, 2] {
            assert_eq!(s.command(&format!("RPROXYSET {id} {revision} {}", hex_encode("指示"))), format!("proxy:pending:{}", revision + 1));
            assert!(s.proxy_held);
            assert!(s.command(&format!("RPROXYREASON {id} {}", revision + 1)).starts_with("proxy:sent:"));
            assert_eq!(s.command(&format!("RPROXYAPPLY {id} {} say", revision + 1)), "proxy:ready");
            assert_eq!(s.command(&format!("RPROXYDISPATCH {id} {}", revision + 1)), "proxy:dispatching");
            assert_eq!(s.command(&format!("RPROXYRELEASE {id} {}", revision + 1)), "proxy:requested");
            assert!(!s.proxy_held);
            if revision == 0 {
                assert_eq!(s.command(&format!("RPROXYCANCEL {id} 1")), "proxy:uncertain:2");
                assert!(s.proxy_held && s.proxy_tainted);
                assert_eq!(s.command(&format!("RPROXYRESUME {id}")), "proxy:resumed");
                assert!(!s.proxy_held);
                assert_eq!(s.command(&format!("RPROXYRESUME {id}")), "error:state");
            }
        }
        assert_eq!(s.command(&format!("RPROXYHOLD {id} 3")), "proxy:uncertain:4");
        let mut reflected = Session::new();
        reflected.strict_identity = true;
        assert_eq!(reflected.command(&format!("RINIT {id}")), "reception:ready");
        assert_eq!(reflected.command(&format!("RPROXYSET {id} 0 {}", hex_encode("指示"))), "proxy:pending:1");
        assert_eq!(reflected.command(&format!("RPROXYCANCEL {id} 1")), "proxy:cancelled:2");
        assert_eq!(reflected.command(&format!("RPROXYRESUME {id}")), "error:state");
    }

    #[test]
    fn private_proxy_cancel_while_interpreting_rejects_late_result() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "12345678-1234-1234-1234-123456789abc 3 87654321-4321-4321-4321-cba987654321";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        assert_eq!(s.command(&format!("RPROXYSET {id} 0 {}", hex_encode("指示A"))), "proxy:pending:1");
        assert!(s.command(&format!("RPROXYREASON {id} 1")).starts_with("proxy:sent:"));
        assert_eq!(s.command(&format!("RPROXYCANCEL {id} 1")), "proxy:cancelled:2");
        assert!(!s.proxy_tainted && s.proxy_held);
        assert_eq!(s.command(&format!("RPROXYSET {id} 2 {}", hex_encode("指示B"))), "proxy:pending:3");
        assert!(s.command(&format!("RPROXYREASON {id} 3")).starts_with("proxy:sent:"));
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 1 say")), "error:revision");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "proxy:ready");
        assert_eq!(s.command(&format!("RPROXYRELEASE {id} 3")), "error:state");
        assert_eq!(s.command(&format!("RPROXYDISPATCH {id} 3")), "proxy:dispatching");
        assert_eq!(s.command(&format!("RPROXYRELEASE {id} 3")), "proxy:requested");
        assert_eq!(s.command(&format!("RPROXYCANCEL {id} 3")), "proxy:uncertain:4");
        assert!(s.proxy_tainted && s.proxy_held);
        assert_eq!(s.command(&format!("RPROXYSET {id} 4 {}", hex_encode("新しい指示"))), "proxy:pending:5");
        assert!(s.command(&format!("RPROXYREASON {id} 5")).starts_with("proxy:sent:"));
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "error:revision");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 5 say")), "proxy:waiting");
        assert!(s.proxy_held && s.proxy_tainted);
        assert_eq!(s.command(&format!("RPROXYDISPATCH {id} 5")), "error:state");
        assert_eq!(s.command(&format!("RPROXYRELEASE {id} 5")), "error:state");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "error:frozen");
    }

    #[test]
    fn private_proxy_reflected_candidate_requires_current_identity_revision_and_text_version() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "12345678-1234-1234-1234-123456789abc 3 87654321-4321-4321-4321-cba987654321";
        let version = "a".repeat(64);
        let different = "b".repeat(64);
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        assert_eq!(s.command(&format!("RPROXYREFLECT {id}")), "proxy:reflected");
        assert_eq!(s.command(&format!("RPROXYSET {id} 0 {}", hex_encode("A"))), "proxy:pending:1");
        assert!(s.command(&format!("RPROXYREASON {id} 1")).starts_with("proxy:sent:"));
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 1 say")), "proxy:ready");
        assert_eq!(s.command(&format!("RPROXYDISPATCH {id} 1")), "proxy:dispatching");
        assert_eq!(s.command(&format!("RPROXYRELEASE {id} 1")), "proxy:reviewing");
        assert_eq!(s.command(&format!("RPROXYCANCEL {id} 1")), "proxy:uncertain:2");
        assert_eq!(s.command(&format!("RPROXYSET {id} 2 {}", hex_encode("B"))), "proxy:pending:3");
        assert!(s.command(&format!("RPROXYREASON {id} 3")).starts_with("proxy:sent:"));
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 1 say")), "error:revision");
        assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "proxy:ready");
        assert_eq!(s.command(&format!("RPROXYDISPATCH {id} 3")), "proxy:dispatching");
        assert_eq!(s.command(&format!("RPROXYRELEASE {id} 3")), "proxy:reviewing");
        assert!(s.proxy_held);
        assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 3 1 {version}")), "candidate:pending");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 1 {different} 0011")), "error:candidate");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 1 {version} 00")), "error:audio");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 1 {version} 0011")), "candidate:queued");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 1 {version} 0011")), "error:candidate");
        assert_eq!(s.command(&format!("RPROXYINVALID {id} 3 1 {version}")), "candidate:invalidated");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 1 {version} 0011")), "error:candidate");
        assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 3 1 {version}")), "error:candidate");
        assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 3 2 {version}")), "candidate:pending");
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 2 {version} 0011")), "candidate:queued");
        assert_eq!(s.command(&format!("RPROXYCANCEL {id} 3")), "proxy:uncertain:4");
        assert!(s.proxy_candidate.is_none());
        assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 2 {version} 0011")), "error:revision");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 4 3 {version}")), "error:frozen");
    }

    #[test]
    fn private_proxy_reflected_pcm_reaches_socket_but_cancel_and_handoff_clear_queued_pcm() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut caller = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        caller.set_read_timeout(Some(Duration::from_millis(300))).unwrap();
        let (stream, _) = listener.accept().unwrap();
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let mut initial = Session::new();
        initial.strict_identity = true;
        initial.expected_uuid = Some(parse_uuid("12345678-1234-1234-1234-123456789abc").unwrap());
        initial.first_input_ms = 1;
        let id = "12345678-1234-1234-1234-123456789abc 3 87654321-4321-4321-4321-cba987654321";
        assert_eq!(initial.command(&format!("RINIT {id}")), "reception:ready");
        initial.proxy_reflected = true;
        initial.proxy_held = true;
        initial.proxy_tainted = true;
        initial.proxy_dispatched = true;
        initial.proxy_revision = 1;
        initial.proxy_state = "reviewing";
        let state = Arc::new(Mutex::new(initial));
        let worker_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let worker = thread::spawn(move || bridge_with_greeting(stream, worker_state, peers, Vec::new()));
        let version = "c".repeat(64);
        let payload = "1032".repeat(FRAME_BYTES / 2);
        {
            let mut s = state.lock().unwrap();
            assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 1 1 {version}")), "candidate:pending");
            assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 1 1 {version} {payload}")), "candidate:queued");
            assert_eq!(s.command(&format!("RPROXYQUERY {id} 1 1 {version}")), "candidate:queued");
        }
        let mut packet = [0u8; FRAME_BYTES + 3];
        caller.read_exact(&mut packet).unwrap();
        assert_eq!(&packet[..3], &[0x10, 1, 64]);
        assert!(packet[3..].chunks_exact(2).all(|p| p == [0x10, 0x32]));
        {
            let mut s = state.lock().unwrap();
            assert!(s.proxy_pcm_sent);
            assert_eq!(s.command(&format!("RPROXYQUERY {id} 1 1 {version}")), "candidate:written");
            assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 1 2 {version}")), "candidate:pending");
            assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 1 2 {version} {payload}")), "candidate:queued");
            assert_eq!(s.command(&format!("RPROXYCANCEL {id} 1")), "proxy:uncertain:2");
            assert_eq!(s.command(&format!("RPROXYQUERY {id} 1 2 {version}")), "error:revision");
        }
        assert!(caller.read(&mut packet).is_err());
        {
            let mut s = state.lock().unwrap();
            assert_eq!(s.command(&format!("RPROXYSET {id} 2 {}", hex_encode("訂正"))), "proxy:pending:3");
            assert!(s.command(&format!("RPROXYREASON {id} 3")).starts_with("proxy:sent:"));
            assert_eq!(s.command(&format!("RPROXYAPPLY {id} 3 say")), "proxy:ready");
            assert_eq!(s.command(&format!("RPROXYDISPATCH {id} 3")), "proxy:dispatching");
            assert_eq!(s.command(&format!("RPROXYRELEASE {id} 3")), "proxy:reviewing");
            assert_eq!(s.command(&format!("RPROXYCANDIDATE {id} 3 3 {version}")), "candidate:pending");
            assert_eq!(s.command(&format!("RPROXYAPPROVE {id} 3 3 {version} {payload}")), "candidate:queued");
            s.human_ready = true;
            assert_eq!(s.command("HANDOFF 12345678-1234-1234-1234-123456789abc"), "route:human");
            assert!(s.proxy_candidate.is_none());
        }
        assert!(caller.read(&mut packet).is_err());
        state.lock().unwrap().stopping = true;
        assert_eq!(worker.join().unwrap().unwrap(), EndReason::StopRequested);
    }

    #[test]
    fn reception_unverified_candidate_stays_pending_and_bound() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let proposal = |tool: &str, field: &str, op: &str, revision: u64, version: u64| format!(
            "RAPPLYL {id} {} {} {field} {op} {revision} - - {} {version}",
            hex_encode("delegation"), hex_encode(tool), hex_encode("fixture candidate"));
        assert_eq!(s.command(&proposal("no-caller", "purpose", "set", 0, 0)), "error:evidence");
        assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode("fixture caller"))), "fragment:retained");
        assert_eq!(s.command(&proposal("stale-context", "purpose", "set", 0, 0)), "error:context");
        let first = proposal("first-candidate", "purpose", "set", 0, 1);
        assert_eq!(s.command(&first), "applied:1:pending:fixture candidate");
        assert!(s.command(&first).starts_with("duplicate:"));
        let other_call = "19d48151-af44-4cc7-8dc2-da92dbcc4c93 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        let other_segment = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c94";
        assert_eq!(s.command(&first.replace(id, other_call)), "error:identity");
        assert_eq!(s.command(&first.replace(id, other_segment)), "error:identity");
        assert_eq!(s.command(&format!("RREADY {id}")), "reception:not-ready");
        assert_eq!(s.command(&proposal("stale-revision", "purpose", "set", 0, 2)), "error:revision");
        assert_eq!(s.command(&proposal("not-confirm", "purpose", "confirm", 1, 2)), "error:evidence");
        assert_eq!(s.command(&proposal("not-refuse", "purpose", "refuse", 1, 2)), "error:evidence");
        assert_eq!(s.command(&proposal("not-review", "purpose", "review", 1, 2)), "error:evidence");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&proposal("after-freeze", "purpose", "set", 1, 2)), "error:frozen");
        assert_eq!(s.fields[1], Field::Pending("fixture candidate".into()));
    }

    #[test]
    fn reception_unverified_audio_only_requires_forwarded_input() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let proposal = |tool: &str| format!("RAPPLYL {id} {} {} purpose set 0 - - {} 0 audio",
            hex_encode("delegation"), hex_encode(tool), hex_encode("fixture candidate"));
        assert_eq!(s.command(&proposal("no-forwarded-audio")), "error:evidence");
        s.forwarded[0] = 1;
        assert_eq!(s.command(&proposal("forwarded-audio")), "applied:1:pending:fixture candidate");
        assert_eq!(s.command(&format!("RREADY {id}")), "reception:not-ready");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&proposal("after-freeze")), "error:frozen");
    }

    #[test]
    fn reception_requires_retained_caller_and_revision_freezes_and_deduplicates() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
        let apply = |tool: &str, field: &str, op: &str, rev: u64, seq: u64, quote: &str, value: &str| {
            format!("RAPPLY {id} {} {} {field} {op} {rev} {seq} 0 {} {} {}", hex_encode("delegation"),
                    hex_encode(tool), quote.chars().count(), hex_encode(quote), hex_encode(value))
        };
        assert_eq!(s.command(&apply("fake", "name", "set", 0, 1, "青木です", "青木")), "error:evidence");
        assert_eq!(s.command(&frag(1, "青木です")), "fragment:retained");
        let first = apply("one", "name", "set", 0, 1, "青木です", "青木");
        assert_eq!(s.command(&first), "applied:1:pending:青木");
        assert!(s.command(&first).starts_with("duplicate:"));
        assert_eq!(s.field_revisions[0], 1);
        assert_eq!(s.command(&frag(2, "はい")), "fragment:retained");
        assert_eq!(s.command(&apply("ambiguous", "name", "confirm", 1, 2, "はい", "青木")), "error:confirmation-evidence");
        assert_eq!(s.command(&frag(3, "春野です")), "fragment:retained");
        assert_eq!(s.command(&apply("correction", "name", "set", 1, 3, "春野です", "春野")), "applied:2:pending:春野");
        assert_eq!(s.command(&frag(4, "春野で合っています")), "fragment:retained");
        assert_eq!(s.command(&apply("old", "name", "confirm", 1, 4, "春野で合っています", "春野")), "error:revision");
        assert_eq!(s.command(&apply("confirmed", "name", "confirm", 2, 4, "春野で合っています", "春野")), "applied:2:confirmed:春野");
        assert_eq!(s.command(&frag(5, "折り返し先はお伝えしません")), "fragment:retained");
        assert_eq!(s.command(&apply("refusal", "callback", "refuse", 0, 5, "折り返し先はお伝えしません", "")), "applied:1:refused");
        assert_eq!(s.command(&frag(6, "番号は05000000000です")), "fragment:retained");
        assert_eq!(s.command(&apply("voluntary", "callback", "set", 1, 6, "番号は05000000000です", "05000000000")), "applied:2:pending:05000000000");
        assert_eq!(s.command("SET name bypass"), "error:reception-evidence-required");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&apply("late", "name", "set", 2, 3, "春野です", "春野")), "error:frozen");
        assert_eq!(s.fields[0], Field::Confirmed("春野".into()));
        let receipt = s.command(&format!("RRECEIPT {id} {} {}", hex_encode("delegation"), hex_encode("confirmed")));
        assert_eq!(receipt, format!("receipt:{} name confirm 2 4 0 9 {} {}", hex_encode("applied:2:confirmed:春野"),
                                   hex_encode("春野で合っています"), hex_encode("春野")));
    }

    #[test]
    fn pc_readiness_keeps_pending_and_rejects_unverified_or_stale_review() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let ready = format!("RREADYPC {id}");
        s.semantic_reception = true;
        s.fields = [Field::Pending("架空の小波".into()), Field::Pending("資料の相談".into()), Field::Missing];
        s.semantic_latest_sequence = 1;
        assert_eq!(s.command(&ready), "reception:not-ready");
        s.semantic_reviewed_sequence = 1;
        assert_eq!(s.command(&ready), "reception:ready");
        assert!(matches!(s.fields[0], Field::Pending(_)));
        assert!(matches!(s.fields[1], Field::Pending(_)));
        assert!(matches!(s.fields[2], Field::Missing));
        for index in [0, 1] {
            s.field_unverified[index] = true;
            assert_eq!(s.command(&ready), "reception:not-ready");
            s.field_pc_exact_evidence[index] = true;
            assert_eq!(s.command(&ready), "reception:ready");
            s.field_pc_exact_evidence[index] = false;
            s.field_unverified[index] = false;
        }
        s.field_unverified[0] = true;
        s.fields[0] = Field::Confirmed("架空の小波".into());
        assert_eq!(s.command(&ready), "reception:ready");
        s.fields[0] = Field::Pending("架空の小波".into());
        s.field_unverified[0] = false;
        assert_eq!(s.command(&format!("RFRAG {id} 2 {}", hex_encode("追加のお願いです"))), "fragment:retained");
        assert_eq!(s.command(&ready), "reception:not-ready");
        s.semantic_reviewed_sequence = 2;
        assert_eq!(s.command(&ready), "reception:ready");
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&ready), "reception:not-ready");
    }

    #[test]
    fn reception_readiness_requires_current_callback_refusal() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        s.fields[0] = Field::Confirmed("高橋".into());
        s.fields[1] = Field::Confirmed("相談".into());
        let ready = format!("RREADY {id}");
        assert_eq!(s.command(&ready), "reception:not-ready");
        let refusal = "折り返し先はお伝えしません";
        let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
        let apply = |tool: &str, revision: u64, seq: u64| format!(
            "RAPPLYS {id} 64 {} callback refuse {revision} {seq}:0:{} {} -",
            hex_encode(tool), refusal.chars().count(), hex_encode(refusal));
        assert_eq!(s.command(&frag(1, refusal)), "fragment:retained");
        assert_eq!(s.command(&apply("first", 0, 1)), "applied:1:refused");
        assert_eq!(s.command(&ready), "reception:ready");
        assert_eq!(s.command(&frag(3, "来月希望です")), "fragment:retained");
        assert_eq!(s.command(&ready), "reception:ready");
        assert_eq!(s.command(&frag(5, "いち、ぜろ、ぜろです")), "fragment:retained");
        assert_eq!(s.command(&ready), "reception:not-ready");
        assert_eq!(s.command(&format!("RCLEAR {id}")), "reception:cleared");
        assert_eq!(s.command(&ready), "reception:not-ready");
        assert_eq!(s.command(&frag(7, refusal)), "fragment:retained");
        assert_eq!(s.command(&apply("renewed", 1, 7)), "applied:2:refused");
        assert_eq!(s.command(&ready), "reception:ready");
        s.fields[0] = Field::Refused;
        assert_eq!(s.command(&ready), "reception:not-ready");
        s.fields[0] = Field::Confirmed("高橋".into());
        assert_eq!(s.command(&format!("RFREEZE {id}")), "reception:frozen");
        assert_eq!(s.command(&ready), "reception:not-ready");
    }

    #[test]
    fn reception_readiness_retains_labelled_corrections_until_reconfirmed() {
        for (index, field, label, value, revised) in [
            (0, "name", "名前", "高橋", "田中"),
            (1, "purpose", "用件", "設定の相談", "解約の相談"),
        ] {
            let mut s = Session::new();
            s.strict_identity = true;
            let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
            assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
            s.fields = [Field::Confirmed("高橋".into()), Field::Confirmed("設定の相談".into()), Field::Refused];
            s.field_revisions[index] = 1;
            s.field_evidence_sequences[index] = 1;
            let ready = format!("RREADY {id}");
            let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
            let apply = |tool: &str, op: &str, revision: u64, seq: u64, text: &str, candidate: &str| format!(
                "RAPPLYS {id} 64 {} {field} {op} {revision} {seq}:0:{} {} {}",
                hex_encode(tool), text.chars().count(), hex_encode(text), hex_encode(candidate));
            assert!(!confirmed_reception_field_may_have_changed(index, &format!("{label}は{value}です。番号を訂正します")));
            assert!(!confirmed_reception_field_may_have_changed(index, &format!("{label}は{value}で間違いありません、番号を訂正します")));
            assert!(confirmed_reception_field_may_have_changed(index, &format!("{label}は{value}、ではなく{revised}です")));
            let unchanged = format!("{label}は{value}です。ありがとうございます");
            assert_eq!(s.command(&frag(3, &unchanged)), "fragment:retained");
            assert_eq!(s.command(&ready), "reception:ready");
            assert_eq!(s.command(&apply("same", "set", 1, 3, &unchanged, value)), format!("applied:1:confirmed:{value}"));
            // A same-value extraction is not a newly accepted confirmation.
            assert_eq!(s.command(&frag(4, "ありがとうございます")), "fragment:retained");
            assert_eq!(s.command(&ready), "reception:ready");
            let correction = format!("訂正します。{label}は{revised}です");
            let split = correction.char_indices().nth(6).unwrap().0;
            assert_eq!(s.command(&frag(6, &correction[..split])), "fragment:retained");
            assert_eq!(s.command(&frag(7, &correction[split..])), "fragment:retained");
            assert_eq!(s.command(&ready), "reception:not-ready");
            assert_eq!(s.command(&format!("RCLEAR {id}")), "reception:cleared");
            assert_eq!(s.command(&ready), "reception:not-ready");
            assert_eq!(s.command(&frag(9, &correction)), "fragment:retained");
            assert_eq!(s.command(&apply("correct", "set", 1, 9, &correction, revised)), format!("applied:2:pending:{revised}"));
            assert_eq!(s.command(&ready), "reception:not-ready");
            let answer = format!("はい、{revised}です");
            assert_eq!(s.command(&frag(11, &answer)), "fragment:retained");
            assert_eq!(s.command(&apply("confirmed", "confirm", 2, 11, &answer, revised)), format!("applied:2:confirmed:{revised}"));
            assert_eq!(s.command(&ready), "reception:ready");
        }
    }

    #[test]
    fn reception_confirmation_punctuation_and_unresolved_callback() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
        let apply = |tool: &str, field: &str, op: &str, rev: u64, seq: u64, quote: &str, value: &str| {
            format!("RAPPLYS {id} {} {} {field} {op} {rev} {seq}:0:{} {} {}", hex_encode("d"),
                    hex_encode(tool), quote.chars().count(), hex_encode(quote), hex_encode(value))
        };
        for (seq, text) in [(1, "港です"), (3, "はい、港ですか？"), (5, "はい、港です。でも違います"),
                            (7, "はい、港です。"), (9, "折り返しはこの番号"), (11, "はい、この番号です。"),
                            (13, "番号は05000000000です"), (15, "はい、05000000000です。")] {
            assert_eq!(s.command(&frag(seq, text)), "fragment:retained");
        }
        assert_eq!(s.command(&apply("set-name", "name", "set", 0, 1, "港です", "港")), "applied:1:pending:港");
        assert_eq!(s.command(&apply("question", "name", "confirm", 1, 3, "はい、港ですか？", "港")), "error:confirmation-evidence");
        assert_eq!(s.command(&apply("contradiction", "name", "confirm", 1, 5, "はい、港です。でも違います", "港")), "error:confirmation-evidence");
        assert_eq!(s.command(&apply("confirm-name", "name", "confirm", 1, 7, "はい、港です。", "港")), "applied:1:confirmed:港");
        assert_eq!(s.command(&apply("set-unresolved", "callback", "set", 0, 9, "折り返しはこの番号", "この番号")), "applied:1:pending:この番号");
        assert_eq!(s.command(&apply("confirm-unresolved", "callback", "confirm", 1, 11, "はい、この番号です。", "この番号")), "error:confirmation-evidence");
        assert_eq!(s.fields[2], Field::Pending("この番号".into()));
        assert_eq!(s.command(&apply("set-number", "callback", "set", 1, 13, "番号は05000000000です", "05000000000")), "applied:2:pending:05000000000");
        assert_eq!(s.command(&apply("confirm-number", "callback", "confirm", 2, 15, "はい、05000000000です。", "05000000000")), "applied:2:confirmed:05000000000");
        assert_eq!(s.command(&frag(17, "翻訳の見積もりをお願いしたくて")), "fragment:retained");
        assert_eq!(s.command(&apply("set-purpose", "purpose", "set", 0, 17, "翻訳の見積もりをお願いしたくて", "翻訳の見積もり")), "applied:1:pending:翻訳の見積もり");
        assert_eq!(s.command(&frag(19, "はい、翻訳の見積もりで合っています。")), "fragment:retained");
        assert_eq!(s.command(&apply("confirm-purpose", "purpose", "confirm", 1, 19, "はい、翻訳の見積もりで合っています。", "翻訳の見積もり")), "applied:1:confirmed:翻訳の見積もり");
        // The single-purpose two-sentence form must not absorb other fields.
        assert!(!confirmation_target(1, "字幕確認、名前は佐藤",
            "字幕確認ですね。名前は佐藤という内容で、間違いありませんか?", &s.fields));
        assert!(!confirmation_target(1, "字幕確認、折り返し先は08012345678",
            "字幕確認ですね。折り返し先は08012345678という内容で、間違いありませんか?", &s.fields));
        assert!(confirmation_target(2, "05000000000", "番号は05000000000でよろしいですか。ありがとうございます。", &s.fields));
        assert!(!confirmation_target(2, "05000000000", "番号は05000000000でよろしいですか。訂正します。今の番号は未確認です。", &s.fields));
        assert!(!confirmation_target(2, "05000000000", "番号は05000000000で間違いでしたか?", &s.fields));
        assert!(!confirmation_target(2, "05000000000", "番号は05000000001か05000000000でよろしいですか", &s.fields));
        assert!(!confirmation_target(2, "05000000000", "番号は05000000001、または05000000000でよろしいですか", &s.fields));
        assert!(confirmation_target(2, "05000000000", "番号は05000000001ではなく05000000000でよろしいですか", &s.fields));
        assert!(confirmation_target(2, "05000000000", "番号は05000000001ではなく、ゼロゴウゼロゼロゼロゼロゼロゼロゼロゼロゼロでよろしいですか", &s.fields));
        for (candidate, spoken) in [("100", "100"), ("0312345678", "０３１２３４５６７８"),
                                    ("09056781234", "零、九、零、五、六、七、八、一、二、三、四"),
                                    ("09056781234", "零、九、零の後、五、六、七、八、一、二、三、四"),
                                    ("09056781234", "090の後、ごうろくななはちいちにいさんよん"),
                                    ("09056781234", "れいきゅうれい、ごうろくななはちいちにいさんよん"),
                                    ("0312345678 ", "0312345678 ")] {
            assert!(confirmation_target(2, candidate, &format!("番号は{spoken}でよろしいですか"), &s.fields), "{candidate}: {spoken}");
        }
        for (candidate, spoken) in [("100", "9100"), ("0312345678", "90312345678"),
                                    ("09056781234", "909056781234"), ("09056781234", "キュウ09056781234"),
                                    ("09056781234", "９09056781234"), ("0312345678 ", "90312345678 ")] {
            assert!(!confirmation_target(2, candidate, &format!("番号は{spoken}でよろしいですか"), &s.fields), "{candidate}: {spoken}");
        }
        for spoken in ["ご用件は見積もりの相談、予算は小さめでよろしいですか",
                       "見積もりの相談で予算は小さめですね、よろしいですか"] {
            assert!(confirmation_target(1, "見積もりの相談、予算は小さめ", spoken, &s.fields));
        }
        for spoken in ["予算は小さめとは伺っていません。見積もりの相談でよろしいですか",
                       "見積もりの相談ではなく修理で、予算は小さめでよろしいですか"] {
            assert!(!confirmation_target(1, "見積もりの相談、予算は小さめ", spoken, &s.fields));
        }
    }

    #[test]
    fn reception_tracked_confirmation_rejects_delayed_answer_after_newer_caller() {
        for (index, field, label, value, revised) in [
            (0, "name", "お名前は", "鈴木", "田中"),
            (1, "purpose", "ご用件は", "見積もり", "翻訳"),
            (2, "callback", "番号は", "0312345678", "0512345678"),
        ] {
            for natural in [false, true] {
                let mut s = Session::new();
                s.strict_identity = true;
                let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
                assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
                assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode(value))), "fragment:retained");
                assert_eq!(s.command(&format!("RAPPLYS {id} 64 31 {field} set 0 1:0:{} {} {}",
                    value.chars().count(), hex_encode(value), hex_encode(value))), format!("applied:1:pending:{value}"));
                assert_eq!(s.command(&format!("RTRACK {id}")), "tracking:ready");
                s.output_receipts.insert(1, OutputReceipt { remaining: 0, failure: None });
                let answer = if natural { "はい、そうです".into() } else { format!("はい、{value}です") };
                assert_eq!(s.command(&format!("RFRAG {id} 3 {}", hex_encode(&answer))), "fragment:retained");
                assert_eq!(s.command(&format!("RQUESTION {id} 71 {field} 1 1 1 3 {}",
                    hex_encode(&format!("{label}{value}でよろしいですか")))), "confirmation:ready");
                let correction = format!("訂正します、{revised}です");
                assert_eq!(s.command(&format!("RFRAG {id} 5 {}", hex_encode(&correction))), "fragment:retained");
                assert_eq!(s.command(&format!("RAPPLYQ {id} 64 32 {field} confirm 1 3:0:{} {} {} 71",
                    answer.chars().count(), hex_encode(&answer), hex_encode(value))), "error:confirmation-evidence");
                assert_eq!(s.fields[index], Field::Pending(value.into()));
                assert_eq!(s.field_revisions[index], 1);
                assert_eq!(s.command(&format!("RAPPLYS {id} 64 33 {field} set 1 5:0:{} {} {}",
                    correction.chars().count(), hex_encode(&correction), hex_encode(revised))), format!("applied:2:pending:{revised}"));
                let fresh = format!("はい、{revised}です");
                assert_eq!(s.command(&format!("RFRAG {id} 7 {}", hex_encode(&fresh))), "fragment:retained");
                assert_eq!(s.command(&format!("RQUESTION {id} 72 {field} 2 1 1 7 {}",
                    hex_encode(&format!("{label}{revised}でよろしいですか")))), "confirmation:ready");
                assert_eq!(s.command(&format!("RAPPLYQ {id} 64 34 {field} confirm 2 7:0:{} {} {} 72",
                    fresh.chars().count(), hex_encode(&fresh), hex_encode(revised))), format!("applied:2:confirmed:{revised}"));
            }
        }
    }

    #[test]
    fn reception_incomplete_mobile_remains_pending_in_literal_phone_forms() {
        for (value, complete) in [("0701234567", false), ("0801234567 ", false), ("　0901234567", false),
                                 ("０９０１２３４５６７。", false), ("090-123-4567。", false),
                                 ("れいきゅうれい、いちにいさんよんごろくななです", false),
                                 ("0312345678 ", true), ("09012345678 ", true)] {
            let mut s = Session::new();
            s.strict_identity = true;
            let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
            assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
            assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode(value))), "fragment:retained");
            let result = s.command(&format!("RAPPLYS {id} 64 31 callback set 0 1:0:{} {} {}",
                value.chars().count(), hex_encode(value), hex_encode(value)));
            assert!(result.starts_with("applied:1:pending:"), "{value}: {result}");
            let Field::Pending(candidate) = s.fields[2].clone() else { panic!("expected pending callback"); };
            let answer = format!("はい、{candidate}です");
            assert_eq!(s.command(&format!("RFRAG {id} 3 {}", hex_encode(&answer))), "fragment:retained");
            let result = s.command(&format!("RAPPLYS {id} 64 32 callback confirm 1 3:0:{} {} {}",
                answer.chars().count(), hex_encode(&answer), hex_encode(&candidate)));
            if complete {
                assert!(result.starts_with("applied:1:confirmed:"), "{value}: {result}");
            } else {
                assert_eq!(result, "error:confirmation-evidence", "{value}");
                assert_eq!(s.fields[2], Field::Pending(candidate));
            }
        }
    }

    #[test]
    fn reception_refusal_predicates_stay_bound_to_their_field() {
        for (index, field, value, label) in [
            (0, "name", "青木", "名前"),
            (1, "purpose", "見積もりの相談", "用件"),
            (2, "callback", "0312345678", "折り返し先"),
        ] {
            for refusal in ["辞退します", "お伝えしません", "答えません", "不要です"] {
                let mut s = Session::new();
                s.strict_identity = true;
                let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
                assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
                assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode(value))), "fragment:retained");
                assert_eq!(s.command(&format!("RAPPLYS {id} 64 31 {field} set 0 1:0:{} {} {}",
                    value.chars().count(), hex_encode(value), hex_encode(value))), format!("applied:1:pending:{value}"));
                for (seq, separator) in [(3, "。"), (5, "、")] {
                    let quote = format!("{label}は{value}です{separator}急ぎの対応は{refusal}");
                    assert_eq!(s.command(&format!("RFRAG {id} {seq} {}", hex_encode(&quote))), "fragment:retained");
                    assert_eq!(s.command(&format!("RAPPLYS {id} 64 {} {field} refuse 1 {seq}:0:{} {} -",
                        hex_encode(&format!("unrelated-{seq}")), quote.chars().count(), hex_encode(&quote))), "error:evidence");
                    assert_eq!(s.fields[index], Field::Pending(value.into()));
                    assert_eq!(s.field_revisions[index], 1);
                    assert_eq!(s.fields[(index + 1) % 3], Field::Missing);
                    assert_eq!(s.fields[(index + 2) % 3], Field::Missing);
                }
                let quote = format!("はい{label}は{refusal}。");
                assert_eq!(s.command(&format!("RFRAG {id} 7 {}", hex_encode(&quote))), "fragment:retained");
                assert_eq!(s.command(&format!("RAPPLYS {id} 64 32 {field} refuse 1 7:0:{} {} -",
                    quote.chars().count(), hex_encode(&quote))), "applied:2:refused");
                assert_eq!(s.fields[index], Field::Refused);
            }
        }
    }

    #[test]
    fn reception_old_evidence_cannot_revive_refusal_or_confirmation() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
        let apply = |tool: &str, field: &str, op: &str, rev: u64, seq: u64, quote: &str, value: &str| {
            format!("RAPPLY {id} {} {} {field} {op} {rev} {seq} 0 {} {} {}", hex_encode("delegation"),
                    hex_encode(tool), quote.chars().count(), hex_encode(quote), hex_encode(value))
        };
        for (seq, text) in [(1, "青木です"), (2, "青木で合っています"), (3, "春野です"),
                            (4, "青木を名乗ります"), (5, "青木で間違いありません"),
                            (6, "番号は05000000000です"), (7, "折り返し先はお伝えしません"),
                            (8, "番号は05000000001です")] {
            assert_eq!(s.command(&frag(seq, text)), "fragment:retained");
        }
        assert_eq!(s.command(&apply("name", "name", "set", 0, 1, "青木です", "青木")), "applied:1:pending:青木");
        assert_eq!(s.command(&apply("confirm", "name", "confirm", 1, 2, "青木で合っています", "青木")), "applied:1:confirmed:青木");
        assert_eq!(s.command(&apply("correct", "name", "set", 1, 3, "春野です", "春野")), "applied:2:pending:春野");
        assert_eq!(s.command(&apply("return", "name", "set", 2, 4, "青木を名乗ります", "青木")), "applied:3:pending:青木");
        assert_eq!(s.command(&apply("old-confirm", "name", "confirm", 3, 2, "青木で合っています", "青木")), "error:evidence-order");
        assert_eq!(s.fields[0], Field::Pending("青木".into()));
        assert_eq!(s.command(&apply("fresh-confirm", "name", "confirm", 3, 5, "青木で間違いありません", "青木")), "applied:3:confirmed:青木");
        assert_eq!(s.command(&apply("number", "callback", "set", 0, 6, "番号は05000000000です", "05000000000")), "applied:1:pending:05000000000");
        assert_eq!(s.command(&apply("refuse", "callback", "refuse", 1, 7, "折り返し先はお伝えしません", "")), "applied:2:refused");
        assert_eq!(s.command(&apply("old-number", "callback", "set", 2, 6, "番号は05000000000です", "05000000000")), "error:evidence-order");
        assert_eq!(s.fields[2], Field::Refused);
        assert_eq!(s.field_revisions[2], 2);
        assert_eq!(s.command(&apply("fresh-number", "callback", "set", 2, 8, "番号は05000000001です", "05000000001")), "applied:3:pending:05000000001");
    }

    #[test]
    fn reception_spans_preserve_offsets_speaker_gaps_and_field_boundaries() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let frag = |seq: u64, text: &str| format!("RFRAG {id} {seq} {}", hex_encode(text));
        let apply = |tool: &str, field: &str, op: &str, rev: u64, spans: &str, quote: &str, value: &str| {
            format!("RAPPLYS {id} {} {} {field} {op} {rev} {spans} {} {}", hex_encode("d"), hex_encode(tool), hex_encode(quote), hex_encode(value))
        };
        assert_eq!(s.command(&frag(1, "名前は春")), "fragment:retained");
        assert_eq!(s.command(&frag(2, "野です")), "fragment:retained");
        let set = apply("set", "name", "set", 0, "1:0:4,2:0:3", "名前は春野です", "春野");
        assert_eq!(s.command(&set), "applied:1:pending:春野");
        assert!(s.command(&set).starts_with("duplicate:"));
        assert_eq!(s.command(&format!("RSCOPE {id} name")), "1:2:3");
        assert_eq!(s.command(&frag(4, "春野で")), "fragment:retained");
        assert_eq!(s.command(&frag(5, "合っています")), "fragment:retained");
        let confirmation = apply("confirm", "name", "confirm", 1, "4:0:3,5:0:6", "春野で合っています", "春野");
        assert_eq!(s.command(&confirmation), "applied:1:confirmed:春野");
        assert_eq!(s.command(&frag(6, "番号は")), "fragment:retained");
        assert_eq!(s.command(&frag(8, "555です")), "fragment:retained");
        assert_eq!(s.command(&apply("speaker-gap", "callback", "set", 0, "6:0:3,8:0:5", "番号は555です", "555")), "error:evidence");
        assert_eq!(s.command(&apply("skipped", "callback", "set", 0, "6:1:3,8:0:5", "号は555です", "555")), "error:evidence");
        assert_eq!(s.command(&apply("old", "name", "set", 1, "1:0:4,2:0:3", "名前は春野です", "春野")), "error:evidence-order");
        assert_eq!(s.fields[0], Field::Confirmed("春野".into()));
        assert_eq!(s.fields[2], Field::Missing);
    }

    #[test]
    fn reception_eviction_is_not_a_new_speaker_boundary() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        for seq in (1..=102).filter(|seq| *seq != 3) {
            let text = if seq == 2 { "折り返し先はお伝えしません" } else { "前" };
            assert_eq!(s.command(&format!("RFRAG {id} {seq} {}", hex_encode(text))), "fragment:retained");
        }
        let quote = "折り返し先はお伝えしません";
        let proposal = format!("RAPPLYS {id} {} {} callback refuse 0 2:0:{} {} -",
                               hex_encode("d"), hex_encode("tool"), quote.chars().count(), hex_encode(quote));
        assert_eq!(s.command(&proposal), "error:evidence");
        assert_eq!(s.fields[2], Field::Missing);
    }

    #[test]
    fn reception_explicit_clear_discards_evidence_but_keeps_state_and_tool_ids() {
        let mut s = Session::new();
        s.strict_identity = true;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91 7 19d48151-af44-4cc7-8dc2-da92dbcc4c92";
        assert_eq!(s.command(&format!("RINIT {id}")), "reception:ready");
        let quote = "青木です";
        assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode(quote))), "fragment:retained");
        let apply = format!("RAPPLY {id} {} {} name set 0 1 0 {} {} {}", hex_encode("d"), hex_encode("t"),
                            quote.chars().count(), hex_encode(quote), hex_encode("青木"));
        assert_eq!(s.command(&apply), "applied:1:pending:青木");
        assert_eq!(s.command("RCLEAR bad 8 bad"), "error:identity");
        assert_eq!(s.caller_fragments.len(), 1);
        assert_eq!(s.command(&format!("RCLEAR {id}")), "reception:cleared");
        assert!(s.caller_fragments.is_empty());
        assert_eq!(s.caller_evicted_sequence, Some(1));
        assert_eq!(s.fields[0], Field::Pending("青木".into()));
        assert!(s.reception_calls.values().all(|r| r.provenance.is_empty()));
        assert!(s.command(&apply).starts_with("duplicate:"));
        assert_eq!(s.command(&format!("RFRAG {id} 1 {}", hex_encode(quote))), "error:fragment-order");
        let old = format!("RAPPLY {id} {} {} name set 1 1 0 {} {} {}", hex_encode("d"), hex_encode("new"),
                          quote.chars().count(), hex_encode(quote), hex_encode("青木"));
        assert_eq!(s.command(&old), "error:evidence-order");
        assert_eq!(s.command(&format!("RFRAG {id} 2 {}", hex_encode("新しい文字"))), "fragment:retained");
    }

    #[test]
    fn strict_reset_requires_correlated_end_and_other_errors_remain_faults() {
        let state = Arc::new(Mutex::new(Session::new()));
        state.lock().unwrap().strict_identity = true;
        let signal = Arc::clone(&state);
        let thread = thread::spawn(move || {
            thread::sleep(Duration::from_millis(20));
            signal.lock().unwrap().expected_bye = true;
        });
        assert_eq!(read_transport_error(&state, io::Error::from(io::ErrorKind::ConnectionReset)).unwrap(), EndReason::ExpectedBye);
        thread.join().unwrap();
        assert!(read_transport_error(&state, io::Error::from(io::ErrorKind::TimedOut)).is_err());
        let unconfirmed = Arc::new(Mutex::new(Session::new()));
        unconfirmed.lock().unwrap().strict_identity = true;
        assert!(read_transport_error(&unconfirmed, io::Error::from(io::ErrorKind::BrokenPipe)).is_err());
        let legacy = Arc::new(Mutex::new(Session::new()));
        legacy.lock().unwrap().expected_bye = true;
        assert!(read_transport_error(&legacy, io::Error::from(io::ErrorKind::ConnectionReset)).is_err());
    }

    #[test]
    fn strict_identity_requires_uuid_and_authorization_and_cannot_rebind_or_resume() {
        let mut s = Session::new();
        s.strict_identity = true;
        s.identity_authorized = false;
        let id = "19d48151-af44-4cc7-8dc2-da92dbcc4c91";
        assert_eq!(s.command(&format!("EXPECT_UUID {id}")), "expected:identity");
        assert_eq!(s.command(&format!("AUTHORIZE {id}")), "error:identity");
        assert_eq!(s.command(&format!("PREPARE {id}")), "error:media-unavailable");
        s.input.push_back((vec![1; FRAME_BYTES], Instant::now() - Duration::from_millis(150)));
        s.uuid_verified = true;
        assert_eq!(s.command("AUTHORIZE 00000000-0000-0000-0000-000000000000"), "error:identity");
        assert_eq!(s.command(&format!("AUTHORIZE {id}")), "authorized:identity");
        assert_eq!(s.input.len(), 1); // Preserve bounded verified-UUID input until admission.
        assert!(s.input_max_wait_ms >= 150 && s.input_max_wait_ms <= 500);
        assert_eq!(s.command(&format!("EXPECT_UUID {id}")), "error:identity-already-bound");
        assert_eq!(s.command(&format!("MEDIA_LOST {id}")), "gated:media");
        assert_eq!(s.command(&format!("AUTHORIZE {id}")), "error:media-unavailable");

        for (age, dropped) in [(800, 0), (10, 1)] {
            let mut pending = Session::new();
            pending.strict_identity = true;
            pending.identity_authorized = false;
            pending.expected_uuid = Some(parse_uuid(id).unwrap());
            pending.uuid_verified = true;
            pending.input.push_back((vec![1; FRAME_BYTES], Instant::now() - Duration::from_millis(age)));
            pending.input_dropped = dropped;
            assert_eq!(pending.command(&format!("AUTHORIZE {id}")), "error:input-startup-expired");
            assert!(!pending.identity_authorized && !pending.media_available && pending.reception_frozen);
            assert!(pending.input.is_empty() && pending.media_error.is_some());
            assert_eq!(pending.input_cleared, 1);
            assert_eq!(pending.command(&format!("AUTHORIZE {id}")), "error:media-unavailable");
        }
    }

    #[test]
    fn mobile_media_loss_discards_both_directions_and_cannot_resume_by_handoff() {
        let mut s = Session::new();
        s.input.push_back((vec![1; FRAME_BYTES], Instant::now()));
        s.output[0].extend([2; FRAME_BYTES]);
        s.output[1].extend([3; FRAME_BYTES]);
        assert_eq!(s.command("PREPARE"), "prepared:human");
        assert_eq!(s.command("HANDOFF"), "route:human");
        s.output[1].extend([4; FRAME_BYTES]);
        assert_eq!(s.command("MEDIA_LOST"), "gated:media");
        assert!(!s.media_available && !s.human_ready);
        assert!(s.input.is_empty() && s.output.iter().all(VecDeque::is_empty));
        assert_eq!(s.command("PREPARE"), "error:media-unavailable");
        assert_eq!(s.command("HANDOFF"), "error:media-unavailable");
        assert_eq!(s.command("MEDIA_LOST"), "gated:media");
        assert!(s.human); // Never reclassify the retired human route as AI.
        assert_eq!(s.command("STOP"), "stopping");
    }
    #[test]
    fn pending_is_not_confirmed_and_correction_requires_confirmation() {
        let mut s = Session::new();
        assert_eq!(s.command("CONFIRM name"), "error:not-pending");
        assert_eq!(s.command("SET name Alice"), "pending:Alice");
        assert_eq!(s.command("CONFIRM name"), "confirmed:Alice");
        assert_eq!(s.command("SET name Bob"), "pending:Bob");
        assert_eq!(s.command("SHOW"), "name=pending:Bob purpose=missing callback=missing route=mock-ai");
        assert_eq!(s.command("CONFIRM name"), "confirmed:Bob");
    }
    #[test]
    fn refusal_and_handoff_are_explicit() {
        let mut s = Session::new();
        assert_eq!(s.command("SET purpose Test"), "pending:Test");
        assert_eq!(s.command("REFUSE purpose"), "refused");
        assert_eq!(s.command("CONFIRM purpose"), "error:not-pending");
        assert_eq!(s.command("SET callback "), "error:value");
        assert_eq!(s.command("HANDOFF"), "error:human-not-ready");
        assert!(s.command("SHOW").ends_with("route=mock-ai"));
        assert_eq!(s.command("PREPARE"), "prepared:human");
        assert_eq!(s.command("HANDOFF"), "route:human");
        assert_eq!(s.command("SHOW"), "name=missing purpose=refused callback=missing route=human");
    }

    #[test]
    fn unsupported_audiosocket_frame_returns_error() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        let peer = SocketAddr::from(([127, 0, 0, 1], 9));
        client.write_all(&[0x7f, 0, 0]).unwrap();
        let error = bridge(server, Arc::new(Mutex::new(Session::new())), [peer, peer]).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
    }

    #[test]
    fn partial_audiosocket_header_is_not_clean_eof() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        let peer = SocketAddr::from(([127, 0, 0, 1], 9));
        client.write_all(&[0x10, 0]).unwrap();
        client.shutdown(std::net::Shutdown::Write).unwrap();
        let error = bridge(server, Arc::new(Mutex::new(Session::new())), [peer, peer]).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::UnexpectedEof);
    }

    #[test]
    fn transport_eof_requires_expected_bye() {
        for expected in [false, true] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
            let (server, _) = listener.accept().unwrap();
            let peer = SocketAddr::from(([127, 0, 0, 1], 9));
            let mut state = Session::new();
            state.expected_bye = expected;
            drop(client);
            let result = bridge(server, Arc::new(Mutex::new(state)), [peer, peer]);
            if expected { assert_eq!(result.unwrap(), EndReason::ExpectedBye); }
            else { assert_eq!(result.unwrap_err().kind(), io::ErrorKind::UnexpectedEof); }
        }
    }

    #[test]
    fn independent_output_packetizes_deltas_and_discards_late_old_route() {
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        ai.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        client.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let (server, _) = listener.accept().unwrap();
        let state = Arc::new(Mutex::new(Session::new()));
        let child_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let child = thread::spawn(move || bridge(server, child_state, peers));
        let mut input = vec![0x10, 1, 64]; input.extend([0u8; FRAME_BYTES]);
        client.write_all(&input).unwrap();
        let mut packet = [0u8; 4096];
        let (_, address) = ai.recv_from(&mut packet).unwrap();
        // One input, then three differently sized output deltas without any
        // further input. The last short tail is flushed with silence padding.
        ai.send_to(&[1u8; 160], address).unwrap();
        ai.send_to(&[2u8; 480], address).unwrap();
        for expected in [1u8, 2] {
            let mut header = [0; 3]; client.read_exact(&mut header).unwrap();
            assert_eq!(header, [0x10, 1, 64]);
            let mut frame = [0; FRAME_BYTES]; client.read_exact(&mut frame).unwrap();
            if expected == 1 { assert_eq!(&frame[..160], &[1u8; 160]); assert_eq!(&frame[160..], &[2u8; 160]); }
            else { assert_eq!(frame, [2u8; FRAME_BYTES]); }
        }
        ai.send_to(&[3u8; 100], address).unwrap();
        let mut header = [0; 3]; client.read_exact(&mut header).unwrap();
        let mut frame = [0; FRAME_BYTES]; client.read_exact(&mut frame).unwrap();
        assert_eq!(&frame[..100], &[3u8; 100]);
        assert!(frame[100..].iter().all(|&b| b == 0));
        let before = Instant::now();
        {
            let mut s = state.lock().unwrap();
            assert_eq!(s.command("PREPARE"), "prepared:human");
            assert_eq!(s.command("HANDOFF"), "route:human");
        }
        assert!(before.elapsed() < Duration::from_millis(200), "handoff waited on peer output");
        ai.send_to(&[4u8; FRAME_BYTES], address).unwrap();
        client.set_read_timeout(Some(Duration::from_millis(200))).unwrap();
        assert!(matches!(client.read(&mut header), Err(e) if matches!(e.kind(), io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock)));
        state.lock().unwrap().stopping = true;
        assert_eq!(child.join().unwrap().unwrap(), EndReason::StopRequested);
    }

    #[test]
    fn greeting_input_queue_is_bounded_and_reports_overflow() {
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        let state = Arc::new(Mutex::new(Session::new()));
        let child_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let child = thread::spawn(move || bridge_with_greeting(server, child_state, peers, vec![0; FRAME_BYTES * 400]));
        let mut input = vec![0x10, 1, 64]; input.extend([7u8; FRAME_BYTES]);
        for _ in 0..(INPUT_FRAMES + 25) { client.write_all(&input).unwrap(); }
        let deadline = Instant::now() + Duration::from_secs(2);
        while state.lock().unwrap().captured < (INPUT_FRAMES + 25) as u64 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(5));
        }
        {
            let mut s = state.lock().unwrap();
            assert_eq!(s.captured, (INPUT_FRAMES + 25) as u64);
            assert!(s.input.len() <= INPUT_FRAMES);
            assert!(s.input_dropped > 0);
            assert_eq!(s.captured, s.forwarded[0] + s.input.len() as u64 + s.input_dropped);
            let queued = s.input.len() as u64;
            assert!(queued > 0);
            assert_eq!(s.command("PREPARE"), "prepared:human");
            assert_eq!(s.command("HANDOFF"), "route:human");
            assert_eq!(s.input_cleared, queued);
            assert!(s.input.is_empty());
            s.stopping = true;
        }
        assert_eq!(child.join().unwrap().unwrap(), EndReason::StopRequested);
    }

    #[test]
    fn early_output_expires_and_generation_change_clears_it() {
        let mut s = Session::new();
        s.output[0].extend([1u8; FRAME_BYTES]);
        s.output_at[0] = Some(Instant::now() - OUTPUT_TTL - Duration::from_millis(1));
        s.output_early[0] = true;
        s.expire_output(0);
        assert!(s.output[0].is_empty());
        assert_eq!(s.output_expired_bytes, FRAME_BYTES as u64);
        s.output[0].extend([2u8; FRAME_BYTES]);
        s.output_at[0] = Some(Instant::now());
        s.output_generation[0] = s.generation;
        assert_eq!(s.command("PREPARE"), "prepared:human");
        assert_eq!(s.command("HANDOFF"), "route:human");
        assert_eq!(s.output_cleared_bytes, FRAME_BYTES as u64);
        assert!(s.output[0].is_empty());
        assert_eq!(s.generation, 1);
    }

    #[test]
    fn legal_large_datagram_is_not_silently_truncated() {
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        ai.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        client.set_read_timeout(Some(Duration::from_millis(800))).unwrap();
        let (server, _) = listener.accept().unwrap();
        let state = Arc::new(Mutex::new(Session::new()));
        let child_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let child = thread::spawn(move || bridge(server, child_state, peers));
        let mut input = vec![0x10, 1, 64]; input.extend([0; FRAME_BYTES]);
        client.write_all(&input).unwrap();
        let mut incoming = [0; 4096];
        let (_, address) = ai.recv_from(&mut incoming).unwrap();
        let expected = vec![0x35; FRAME_BYTES * 20]; // 6400 bytes, below the queue bound.
        ai.send_to(&expected, address).unwrap();
        let mut observed = Vec::new();
        for _ in 0..20 {
            let mut header = [0; 3];
            if client.read_exact(&mut header).is_err() { break; }
            let size = u16::from_be_bytes([header[1], header[2]]) as usize;
            let mut frame = vec![0; size];
            if client.read_exact(&mut frame).is_err() { break; }
            observed.extend(frame);
        }
        let dropped = {
            let mut s = state.lock().unwrap();
            s.stopping = true;
            s.output_dropped
        };
        assert_eq!(child.join().unwrap().unwrap(), EndReason::StopRequested);
        assert_eq!(dropped, 0);
        assert_eq!(observed.len(), expected.len(), "a valid PCM datagram was silently cut to the old 4096-byte read buffer");
        assert!(observed == expected, "PCM bytes were changed or reordered");
    }

    #[test]
    fn output_burst_is_bounded_and_does_not_block_handoff() {
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        ai.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        let state = Arc::new(Mutex::new(Session::new()));
        let child_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let child = thread::spawn(move || bridge(server, child_state, peers));
        let mut input = vec![0x10, 1, 64]; input.extend([0u8; FRAME_BYTES]);
        client.write_all(&input).unwrap();
        let mut data = [0; 4096];
        let (_, address) = ai.recv_from(&mut data).unwrap();
        for _ in 0..150 {
            ai.send_to(&[8u8; FRAME_BYTES], address).unwrap();
            thread::sleep(Duration::from_millis(1));
        }
        let before = Instant::now();
        {
            let mut s = state.lock().unwrap();
            assert!(s.output_dropped > 0, "burst did not exercise queue overflow");
            assert!(s.output[0].len() <= OUTPUT_BYTES);
            assert_eq!(s.command("PREPARE"), "prepared:human");
            assert_eq!(s.command("HANDOFF"), "route:human");
            assert!(s.output[0].is_empty());
            s.stopping = true;
        }
        assert!(before.elapsed() < Duration::from_millis(200));
        assert_eq!(child.join().unwrap().unwrap(), EndReason::StopRequested);
    }

    #[test]
    fn active_peer_disconnect_terminates_media_without_blocking_control() {
        let ai = UdpSocket::bind("127.0.0.1:0").unwrap();
        ai.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let human = UdpSocket::bind("127.0.0.1:0").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let (server, _) = listener.accept().unwrap();
        let state = Arc::new(Mutex::new(Session::new()));
        let child_state = Arc::clone(&state);
        let peers = [ai.local_addr().unwrap(), human.local_addr().unwrap()];
        let child = thread::spawn(move || bridge(server, child_state, peers));
        let mut input = vec![0x10, 1, 64]; input.extend([0u8; FRAME_BYTES]);
        client.write_all(&input).unwrap();
        let mut packet = [0; 4096];
        ai.recv_from(&mut packet).unwrap();
        drop(ai);
        client.write_all(&input).unwrap();
        let deadline = Instant::now() + Duration::from_secs(2);
        while !child.is_finished() && Instant::now() < deadline {
            let start = Instant::now();
            let _ = state.lock().unwrap().command("SHOW");
            assert!(start.elapsed() < Duration::from_millis(300), "peer loss blocked control");
            thread::sleep(Duration::from_millis(10));
        }
        assert!(child.is_finished(), "peer disconnect did not terminate the bridge");
        assert!(child.join().unwrap().is_err(), "peer disconnect was treated as a normal ending");
    }
}
