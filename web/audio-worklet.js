/* PCM16/8k transport, bounded playback, no persistent audio or transcripts. */
class DenwaAudio extends AudioWorkletProcessor {
  constructor(options) {
    super();
    this.mode = options.processorOptions.mode;
    this.diagnose = options.processorOptions.diagnose === true;
    this.clip = options.processorOptions.fixture || null;
    this.framePeak = 0;
    this.epoch = 0;
    this.gain = 0.06;
    this.queue = [];
    this.frame = null;
    this.index = 0;
    this.playPhase = 0;
    this.capturePhase = 0;
    // Average the microphone over each 8 kHz period instead of picking one
    // sample: plain decimation folded 4-24 kHz noise into the speech band.
    this.captureSum = 0; this.captureCount = 0;
    this.input = [];
    this.position = 0;
    this.enabled = true;
    this.captureBarrier = null;
    this.port.onmessage = ({data}) => {
      if (data.type === "reset") {
        this.queue = []; this.frame = null; this.index = 0; this.playPhase = 0;
        this.input = []; this.epoch = data.epoch; this.framePeak = 0;
        if (this.mode === "speech") this.position = 0;
        this.port.postMessage({type: "reset_ack", epoch: this.epoch});
      } else if (data.type === "audio" && data.epoch === this.epoch) {
        if (this.queue.length >= 8) { this.queue = []; this.frame = null; }
        this.queue.push(data.pcm);
      } else if (data.type === "clear-playback") {
        // Keep the capture buffer and clock: caller speech is independent of
        // retiring old output during a fixed closing.
        this.queue = []; this.frame = null; this.index = 0; this.framePeak = 0;
      } else if (data.type === "capture-barrier" && this.mode === "microphone") {
        this.captureBarrier = data.token;
      } else if (data.type === "gain") {
        this.gain = data.value;
      } else if (data.type === "stop") {
        this.enabled = false; this.queue = []; this.frame = null; this.input = [];
      }
    };
  }
  process(inputs, outputs) {
    const out = outputs[0][0], mic = inputs[0] && inputs[0][0];
    if (!this.enabled) { out.fill(0); return false; }
    for (let i = 0; i < out.length; i++) {
      if (this.mode === "microphone" && mic) { this.captureSum += mic[i]; this.captureCount++; }
      this.capturePhase += 8000;
      if (this.capturePhase >= sampleRate) {
        this.capturePhase -= sampleRate;
        if (this.mode !== "listen") {
        const averaged = this.captureCount ? this.captureSum / this.captureCount : 0;
        this.captureSum = 0; this.captureCount = 0;
        const v = this.mode === "speech" ? this.clip[this.position++ % this.clip.length] / 32768 :
          this.mode === "synthetic" ? 0.275 * Math.sin(2 * Math.PI * 900 * this.position++ / 8000) : averaged;
        this.input.push(Math.round(Math.max(-1, Math.min(1, v)) * 32767));
        if (this.input.length === 160) {
          const pcm = Int16Array.from(this.input); this.input = [];
          this.port.postMessage({type: "input", pcm, epoch: this.epoch, capturedAt: currentTime + i / sampleRate}, [pcm.buffer]);
          if (this.captureBarrier !== null) {
            this.port.postMessage({type: "capture-barrier", token: this.captureBarrier});
            this.captureBarrier = null;
          }
        }
        }
      }
      if (!this.frame && this.queue.length) { this.frame = this.queue.shift(); this.index = 0; }
      out[i] = this.frame ? this.frame[this.index] / 32768 * this.gain : 0;
      this.framePeak = Math.max(this.framePeak, Math.abs(out[i]));
      this.playPhase += 8000;
      if (this.playPhase >= sampleRate) {
        this.playPhase -= sampleRate;
        if (this.frame && ++this.index >= this.frame.length) {
          const event = {type: "played", frames: 1, epoch: this.epoch, postGainPeak: this.framePeak};
          // Only fixed synthetic speech mode exposes these small diagnostics.
          // They describe consumed source PCM before gain, not audible sound.
          if (this.mode === "speech" || (this.mode === "listen" && this.diagnose)) {
            event.sourceFeaturesBeforeGain = [];
            for (let p = 0; p < this.frame.length; p += 10) {
              let sum = 0; for (let j = p; j < p + 10; j++) sum += this.frame[j];
              event.sourceFeaturesBeforeGain.push(sum / 10);
            }
          }
          this.frame = null;
          this.framePeak = 0;
          this.port.postMessage(event);
        }
      }
    }
    return true;
  }
}
registerProcessor("denwamate-audio", DenwaAudio);
